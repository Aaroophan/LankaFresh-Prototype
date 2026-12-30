"""Task 5 deployment operator. Local checks are default-offline; live actions opt in."""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from deployment_checks import (
    AwsInventory, DeploymentError, FUNCTIONS, TABLES, QUEUES, SCHEDULES, GROUP, BUS, RULE, ROLES, API, REGION, PROFILE, PREFIX,
    require, resource_addresses,
)
from lanka_fresh_common.time_utils import utc_timestamp

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
ACCOUNT = re.compile(r"[0-9]{12}")
SHA256 = re.compile(r"[a-f0-9]{64}")
ACTIONS = resource_addresses()
CONFIG = Config(connect_timeout=3, read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 2},
                ignore_configured_endpoint_urls=True)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")


def credit_gate(confirmed, credits):
    """A manual evidence gate, not a billing API or hard cost cap."""
    try:
        amount = Decimal(credits or "")
    except InvalidOperation:
        amount = Decimal("NaN")
    require(confirmed and amount.is_finite() and amount >= 5,
            "Confirm active Free Plan and at least USD 5 remaining credits in Billing first.")


def validate_plan(plan, kind, before, account):
    """Reject arbitrary replacement/update/import, wrong variables and scope."""
    require(not plan.get("errored") and plan.get("complete", True)
            and plan.get("applyable", True), "Terraform plan is not complete/applyable.")
    variables = plan.get("variables", {})
    expected = {"aws_region": REGION, "aws_profile": PROFILE,
                "expected_account_id": account, "project_prefix": PREFIX,
                "log_retention_days": 7, "recovery_interval_minutes": 5}
    require(all(variables.get(k, {}).get("value") == v for k, v in expected.items()),
            "Plan variables do not match the approved prototype.")
    require(not plan.get("resource_drift"), "Unexpected drift; reconcile privately before proceeding.")
    changes = plan.get("resource_changes", [])
    found = set()
    for row in changes:
        address = row.get("address")
        change = row.get("change", {})
        require(address in ACTIONS and address not in found and row.get("mode") == "managed"
                and row.get("provider_name") == "registry.terraform.io/hashicorp/aws"
                and not row.get("previous_address") and not change.get("importing")
                and change.get("actions") == (["create"] if kind == "create" else ["delete"]),
                "Unexpected resource address or action in saved plan.")
        found.add(address)
    expected_addresses = ACTIONS if kind == "create" else set(before)
    require(found == expected_addresses and bool(found),
            "Saved plan does not match the expected resource inventory.")
    require(not before if kind == "create" else set(before) <= ACTIONS,
            "Unexpected existing state; do not create or destroy.")
    return sorted(found)


def state_resources(show):
    root = show.get("values", {}).get("root_module", {})
    require(not root.get("child_modules"), "Unexpected child modules in Terraform state.")
    resources = {}
    for row in root.get("resources", []):
        address = row.get("address")
        require(address in ACTIONS and address not in resources and row.get("mode") == "managed"
                and row.get("provider_name") == "registry.terraform.io/hashicorp/aws",
                "State contains unexpected resources; stop.")
        resources[address] = row["values"]
    return resources


def state_ids(resources):
    return {
        "api_id": resources.get("aws_api_gateway_rest_api.orders", {}).get("id"),
        "mapping_id": resources.get("aws_lambda_event_source_mapping.outbox", {}).get("uuid")
                      or resources.get("aws_lambda_event_source_mapping.outbox", {}).get("id"),
    }


def validate_state_identity(resources, account):
    """Guard exact names/account where the provider stores stable identifiers."""
    for key, (name, _) in TABLES.items():
        row = resources.get(f'aws_dynamodb_table.context["{key}"]')
        if row is not None:
            require(row.get("name") == name and row.get("arn") ==
                    f"arn:aws:dynamodb:{REGION}:{account}:table/{name}", "Unexpected table state identity.")
    for key, name in FUNCTIONS.items():
        row = resources.get(f'aws_lambda_function.context["{key}"]')
        if row is not None:
            require(row.get("function_name") == name and row.get("arn") ==
                    f"arn:aws:lambda:{REGION}:{account}:function:{name}", "Unexpected Lambda state identity.")
    expected_names = {
        "aws_api_gateway_rest_api.orders": API,
        "aws_cloudwatch_event_bus.domain": BUS,
        "aws_cloudwatch_event_rule.order_placed": RULE,
        "aws_scheduler_schedule_group.recovery": GROUP,
        "aws_iam_role.scheduler": ROLES["scheduler"],
    }
    for key, name in FUNCTIONS.items():
        expected_names[f'aws_iam_role.lambda["{key}"]'] = ROLES[key]
        expected_names[f'aws_cloudwatch_log_group.lambda["{key}"]'] = "/aws/lambda/" + name
    for key, name in QUEUES.items():
        expected_names[f'aws_sqs_queue.events["{key}"]'] = name
    for key, (name, _) in SCHEDULES.items():
        expected_names[f'aws_scheduler_schedule.recovery["{key}"]'] = name
    for address, expected in expected_names.items():
        if address in resources:
            require(resources[address].get("name") == expected, "State contains an unexpected resource name.")
    api_id = state_ids(resources)["api_id"]
    for address, row in resources.items():
        for field in ("arn", "execution_arn", "stream_arn", "role_arn", "event_source_arn"):
            arn = row.get(field)
            if isinstance(arn, str) and arn.startswith("arn:aws:"):
                parts = arn.split(":", 5)
                # API Gateway control-plane ARNs have an empty account segment.
                # Its execute-api ARN is account scoped; the API id is also
                # independently checked via its named state and AWS inventory.
                api_path = f"/restapis/{api_id}"
                api_control = (len(parts) == 6 and address.startswith("aws_api_gateway_")
                               and parts[2] == "apigateway" and parts[3] == REGION
                               and parts[4] == "" and bool(api_id)
                               and (parts[5] == api_path or parts[5].startswith(api_path + "/")))
                require(api_control or (len(parts) == 6 and parts[3] in ("", REGION)
                        and parts[4] == account), "State ARN points outside the expected account/region.")
    # Check queue policies and API children actually reference the owning root
    # instances, not other objects accidentally imported at a familiar address.
    for key, name in QUEUES.items():
        row = resources.get(f'aws_sqs_queue_policy.eventbridge["{key}"]')
        if row is not None:
            require(row.get("queue_url") == f"https://sqs.{REGION}.amazonaws.com/{account}/{name}",
                    "Queue policy state points outside the deployment.")
    for key, name in ROLES.items():
        address = ("aws_iam_role_policy.scheduler" if key == "scheduler"
                   else f'aws_iam_role_policy.lambda["{key}"]')
        if address in resources:
            require(resources[address].get("role") == name, "IAM policy state points to another role.")
    for key, name in QUEUES.items():
        address = f'aws_sqs_queue.events["{key}"]'
        if address in resources:
            require(resources[address].get("url") == f"https://sqs.{REGION}.amazonaws.com/{account}/{name}",
                    "Queue state URL mismatch.")
    for key in SCHEDULES:
        address = f'aws_scheduler_schedule.recovery["{key}"]'
        if address in resources:
            require(resources[address].get("group_name") == GROUP,
                    "Schedule state points to another group.")
    for address, row in resources.items():
        if address.startswith("aws_api_gateway_") and address != "aws_api_gateway_rest_api.orders":
            require(api_id and row.get("rest_api_id") == api_id, "API child state points to another API.")



class Operator:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.infra = self.root / "infrastructure"
        self.state = self.infra / "terraform.tfstate"
        self.raw = self.root / "evidence" / "raw" / "deployment"

    def call(self, args, capture=False, env=None):
        # Shell is never used. Raw terraform show/outputs stay in process.
        result = subprocess.run([str(a) for a in args], cwd=self.root,
                                env=env, capture_output=capture, text=True,
                                encoding="utf-8", errors="replace", check=False)
        require(result.returncode == 0,
                f"{Path(str(args[0])).name} failed (exit {result.returncode}); inspect local diagnostics.")
        return result.stdout if capture else ""

    def tf(self, *args, capture=False, env=None):
        return self.call(["terraform", f"-chdir={self.infra}", *args],
                         capture=capture, env=env)

    def safe_environment(self, account=None):
        env = os.environ.copy()
        account_var = "TF_VAR_expected_account_id"
        # Windows exposes uppercase keys through os.environ. Recognize only
        # the approved account variable, irrespective of that normalization.
        account_keys = [k for k in env if k.upper() == account_var.upper()]
        forbidden = [k for k in env if k.upper().startswith(("TF_CLI_ARGS", "TF_VAR_", "AWS_ENDPOINT_URL"))
                     and k not in account_keys]
        require(not forbidden and not env.get("TF_DATA_DIR")
                and env.get("TF_WORKSPACE", "default") == "default",
                "Remove Terraform CLI/variable/workspace or AWS endpoint overrides.")
        require(not env.get("TF_CLI_CONFIG_FILE") and not env.get("TF_LOG"),
                "Remove custom Terraform CLI configuration/logging overrides.")
        unwanted = [p for p in self.infra.iterdir() if
                    p.name.endswith((".tfvars", ".tfvars.json", ".tf.json"))
                    or p.name in ("override.tf", "override.tf.json")
                    or p.name.endswith(("_override.tf", "_override.tf.json"))]
        require(not unwanted, "Use the fixed prototype defaults and the private account environment variable, not tfvars/overrides.")
        # Terraform variable names are case-sensitive. Pass one canonical
        # environment entry to the child, not two differently cased keys.
        account_value = account if account is not None else os.environ.get(account_var)
        for key in account_keys:
            env.pop(key)
        if account_value:
            env[account_var] = account_value
        env.update({"AWS_REGION": REGION, "AWS_DEFAULT_REGION": REGION,
                    "AWS_PROFILE": PROFILE, "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true",
                    "AWS_EC2_METADATA_DISABLED": "true", "TF_IN_AUTOMATION": "1",
                    "TF_INPUT": "0", "AWS_PAGER": ""})
        return env

    def local_check(self, env):
        require((3, 12) <= sys.version_info[:2] < (3, 15), "Unsupported Python version.")
        self.call(["aws", "--version"], env=env)
        self.tf("version", env=env)
        self.call([sys.executable, "-m", "pytest", "--version"], env=env)
        self.call([sys.executable, "scripts/package_lambdas.py"], env=env)
        self.package_check(env)
        self.tf("fmt", "-check", "-recursive", env=env)
        self.tf("validate", env=env)
        print("LOCAL_CHECK passed. No AWS authentication or resource calls performed.")

    def package_check(self, env):
        self.call([sys.executable, "scripts/package_lambdas.py", "--check"], env=env)

    def workspace(self, env):
        backend = self.infra / ".terraform" / "terraform.tfstate"
        if backend.exists():
            data = json.loads(backend.read_text(encoding="utf-8"))
            require(data.get("backend", {}).get("type") in (None, "local"),
                    "Only local Terraform state is supported.")
            config = data.get("backend", {}).get("config") or {}
            require(not any(config.get(k) for k in ("path", "workspace_dir")),
                    "Custom Terraform state paths are not supported.")
        require(self.tf("workspace", "show", capture=True, env=env).strip() == "default",
                "Only the local default Terraform workspace is supported.")

    def resources(self, env):
        if not self.state.exists():
            # A remote backend, alternate state directory, or workspace is not supported.
            require(not (self.infra / "terraform.tfstate.d").exists(), "Unexpected workspace state directory.")
            return {}
        return state_resources(json.loads(self.tf("show", "-json", capture=True, env=env)))

    def session(self, account):
        s = boto3.Session(profile_name=PROFILE, region_name=REGION)
        actual = s.client("sts", config=CONFIG).get_caller_identity()["Account"]
        require(actual == account, "AWS account mismatch. No deployment or inspection performed.")
        return AwsInventory(s, account, CONFIG)

    def fingerprints(self):
        files = list(self.infra.glob("*.tf")) + [self.infra / ".terraform.lock.hcl"]
        files += list((self.root / "src").rglob("*.py"))
        files += [self.root / "build" / "lambdas" / name
                  for name in ("manifest.json", *(k + ".zip" for k in FUNCTIONS))]
        return {p.relative_to(self.root).as_posix(): digest(p) for p in sorted(files)}

    def code_hashes(self):
        return {k: base64.b64encode(bytes.fromhex(digest(self.root / "build" / "lambdas" / (k + ".zip")))).decode("ascii")
                for k in FUNCTIONS}

    def state_hash(self):
        return digest(self.state) if self.state.exists() else None

    def folder(self, run_id, kind):
        require(isinstance(run_id, str) and RUN_ID.fullmatch(run_id), "Provide a safe fresh --run-id.")
        path = self.raw / run_id / kind
        require(self.raw.resolve() == self.root / "evidence" / "raw" / "deployment"
                and path.resolve().is_relative_to(self.raw.resolve()), "Unsafe deployment evidence path.")
        return path

    def plan(self, kind, run_id, account, env, inventory):
        self.workspace(env)
        self.package_check(env)
        before = self.resources(env)
        validate_state_identity(before, account)
        if kind == "create":
            require(not before, "State is not empty. Do not run initial creation again.")
            require(not any(v is not None for v in inventory.discover().values()),
                    "Existing prototype resource names detected. Do not import or overwrite them.")
        else:
            require(bool(before), "State is empty; use verify-cleanup and investigate any orphans.")
        path = self.folder(run_id, kind)
        path.mkdir(parents=True, exist_ok=False)
        planfile = path / "reviewed.tfplan"
        initial_state = self.state_hash()
        fingerprint = self.fingerprints()
        self.tf("plan", *(["-destroy"] if kind == "destroy" else []),
                "-input=false", "-lock-timeout=30s", "-parallelism=3", "-no-color",
                f"-out={planfile}", env=env)
        result = json.loads(self.tf("show", "-json", planfile, capture=True, env=env))
        addresses = validate_plan(result, kind, before, account)
        require(self.state_hash() == initial_state and self.fingerprints() == fingerprint,
                "State or packages changed during planning. Review a new plan.")
        meta = {"kind": kind, "account": account, "profile": PROFILE, "region": REGION,
                "planSha256": digest(planfile), "stateSha256": initial_state,
                "files": fingerprint, "addresses": addresses, "ids": state_ids(before)}
        write_new(path / "private-plan.json", meta)
        print(json.dumps({"action": kind + "-plan", "resources": len(addresses),
                          "planSha256": meta["planSha256"], "mode": "LIVE_PLAN",
                          "createdAt": utc_timestamp()}, indent=2))
        print("Review the saved plan with show-plan before approving its SHA-256.")

    def reviewed(self, kind, run_id, account, env):
        path = self.folder(run_id, kind)
        meta = json.loads((path / "private-plan.json").read_text(encoding="utf-8"))
        planfile = path / "reviewed.tfplan"
        require(meta["kind"] == kind and meta["account"] == account
                and meta["region"] == REGION and meta["profile"] == PROFILE
                and digest(planfile) == meta["planSha256"], "Saved plan identity/hash mismatch.")
        require(self.fingerprints() == meta["files"] and self.state_hash() == meta["stateSha256"],
                "State, configuration or packages changed; make a new reviewed plan.")
        self.workspace(env)
        before = self.resources(env)
        validate_state_identity(before, account)
        data = json.loads(self.tf("show", "-json", planfile, capture=True, env=env))
        require(validate_plan(data, kind, before, account) == meta["addresses"],
                "Saved plan address mismatch.")
        return path, meta, planfile

    def apply(self, kind, run_id, account, env, approval, inventory):
        path, meta, planfile = self.reviewed(kind, run_id, account, env)
        require(isinstance(approval, str) and SHA256.fullmatch(approval)
                and approval == meta["planSha256"], "Approve the exact reviewed plan SHA-256.")
        if kind == "create":
            require(not any(v is not None for v in inventory.discover().values()),
                    "Prototype resources now exist. Stop and investigate.")
        write_new(path / "apply-attempt.json", {"startedAt": utc_timestamp(), "kind": kind,
                                               "planSha256": approval})
        # Saved plan is the only apply input. Never auto-approve a fresh plan.
        self.tf("apply", "-input=false", "-lock-timeout=30s", "-parallelism=3",
                "-no-color", planfile, env=env)
        write_new(path / "apply-complete.json", {"completedAt": utc_timestamp(), "kind": kind,
                                                "planSha256": approval})
        print("Saved plan applied. Run independent verification next.")

    def verify(self, run_id, account, env, inventory):
        self.workspace(env)
        self.package_check(env)
        resources = self.resources(env)
        validate_state_identity(resources, account)
        require(set(resources) == ACTIONS, "State does not contain the complete 42-resource prototype.")
        ids = state_ids(resources)
        require(all(ids.values()), "Missing API/stream mapping identity in state.")
        checks = inventory.verify(ids, self.code_hashes(), resources)
        report = {"mode": "LIVE", "capturedAt": utc_timestamp(), "stateResourceCount": len(resources),
                  "checkedResourceGroups": checks, "status": "VERIFIED_CONFIGURATION"}
        path = self.folder(run_id, "create") / "verified.json"
        write_new(path, report)
        print(json.dumps(report, indent=2))

    def cleanup(self, run_id, account, env, inventory):
        """Independent exact-name lookup; absence never inferred from permission errors."""
        self.workspace(env)
        require(not self.resources(env), "Terraform state is not empty. Reconcile destroy first.")
        path = self.folder(run_id, "destroy")
        meta = json.loads((path / "private-plan.json").read_text(encoding="utf-8"))
        require(meta["kind"] == "destroy" and meta["account"] == account
                and meta["region"] == REGION and meta["profile"] == PROFILE
                and set(meta["addresses"]) <= ACTIONS, "Cleanup evidence belongs to a different deployment.")
        # No credit/free-plan gate for cleanup. Eventual consistency is bounded.
        for attempt in range(4):
            remaining = [k for k, v in inventory.discover(**meta["ids"]).items() if v is not None]
            if not remaining:
                report = {"mode": "LIVE", "capturedAt": utc_timestamp(), "stateResourceCount": 0,
                          "remainingNamedResources": [], "status": "ABSENCE_VERIFIED"}
                write_new(path / "cleanup-verified.json", report)
                print(json.dumps(report, indent=2))
                return
            if attempt < 3:
                time.sleep(25)
        raise DeploymentError("Resources still present: " + ", ".join(remaining) +
                              ". Do not delete untracked resources automatically.")


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("local-check", "preflight", "plan", "show-plan",
                                        "apply", "verify", "destroy-plan", "destroy-apply",
                                        "verify-cleanup"))
    cli.add_argument("--live", action="store_true", help="Task 5 only.")
    cli.add_argument("--run-id")
    cli.add_argument("--confirm-free-plan", action="store_true",
                     help="Manual current Billing console confirmation.")
    cli.add_argument("--credits-usd", help="Manually observed remaining credits, USD.")
    cli.add_argument("--kind", choices=("create", "destroy"), default="create",
                     help="Saved plan selection for show-plan.")
    cli.add_argument("--approve-plan", help="Exact SHA-256 printed after plan and human review.")
    return cli


def main(argv=None, operator=None):
    args = parser().parse_args(argv)
    op = operator or Operator()
    try:
        if args.action == "local-check":
            require(not args.live, "local-check does not accept --live.")
            op.local_check(op.safe_environment())
            return 0
        require(args.live and RUN_ID.fullmatch(args.run_id or ""),
                "Task 5 live operations require --live and --run-id.")
        account = os.environ.get("TF_VAR_expected_account_id", "")
        require(ACCOUNT.fullmatch(account), "Set the verified account privately in TF_VAR_expected_account_id.")
        if args.action in ("preflight", "plan", "apply"):
            credit_gate(args.confirm_free_plan, args.credits_usd)
        if args.action in ("apply", "destroy-apply"):
            require(SHA256.fullmatch(args.approve_plan or ""), "Provide the exact reviewed plan SHA-256.")
        env = op.safe_environment(account)
        inventory = op.session(account)
        if args.action == "preflight":
            op.workspace(env)
            op.package_check(env)
            op.tf("validate", env=env)
            require(not op.resources(env), "Existing Terraform state; do not start a new deployment.")
            require(not any(v is not None for v in inventory.discover().values()),
                    "Existing resource name collision; stop.")
            write_new(op.folder(args.run_id, "preflight") / "checks.json",
                      {"mode": "LIVE_READ_ONLY", "capturedAt": utc_timestamp(),
                       "accountMatch": True, "region": REGION, "manualFreePlanConfirmed": True,
                       "minimumCreditsConfirmed": True, "nameCollision": False,
                       "creationPermissions": "UNVERIFIED"})
            print("Preflight passed (read-only). Creation/PassRole permissions remain unverified.")
        elif args.action in ("plan", "destroy-plan"):
            op.plan("create" if args.action == "plan" else "destroy", args.run_id,
                    account, env, inventory)
        elif args.action == "show-plan":
            _, meta, planfile = op.reviewed(args.kind, args.run_id, account, env)
            op.tf("show", "-no-color", planfile, env=env)
            print("Reviewed plan SHA-256:", meta["planSha256"])
        elif args.action in ("apply", "destroy-apply"):
            op.apply("create" if args.action == "apply" else "destroy", args.run_id,
                     account, env, args.approve_plan, inventory)
        elif args.action == "verify":
            op.verify(args.run_id, account, env, inventory)
        else:
            op.cleanup(args.run_id, account, env, inventory)
        return 0
    except DeploymentError as exc:
        print("STOP:", str(exc), file=sys.stderr)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        safe_code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code) else "AWS_ERROR"
        print("STOP: AWS read failed (" + safe_code +
              "). Access denial is not resource absence. Do not retry blindly.", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, BotoCoreError) as exc:
        # Do not disclose raw AWS errors, state JSON, account or tokens.
        print("STOP: deployment operation failed (" + type(exc).__name__ +
              "). Inspect local diagnostics privately; do not retry blindly.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
