locals {
  # The offline packager writes this ignored build directory. Source maps
  # guard against accidentally deploying stale or modified ZIP artifacts.
  source_root = "${path.module}/../src"
  package_dir = "${path.module}/../build/lambdas"
  package_manifest = try(
    jsondecode(file("${local.package_dir}/manifest.json")),
    {}
  )

  source_hashes = {
    for package in keys(local.lambda_names) : package => {
      for path in setunion(
        fileset(local.source_root, "${package}/**/*.py"),
        fileset(local.source_root, "lanka_fresh_common/**/*.py")
      ) : path => filesha256("${local.source_root}/${path}")
    }
  }
}
