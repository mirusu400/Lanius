fn main() {
    println!("cargo:rerun-if-env-changed=LANIUS_POSTHOG_TOKEN");
    println!("cargo:rerun-if-env-changed=LANIUS_RELEASE_CHANNEL");
    println!("cargo:rerun-if-env-changed=LANIUS_RELEASE_VERSION");
    tauri_build::build();

    // tauri-build links its Windows resource, which carries the Common
    // Controls v6 manifest, into binaries only. Examples need it too, or the
    // capture smoke test fails to start with STATUS_ENTRYPOINT_NOT_FOUND.
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc") {
        let out_dir = std::env::var("OUT_DIR").expect("cargo sets OUT_DIR");
        let resource = std::path::Path::new(&out_dir).join("resource.lib");
        println!("cargo:rustc-link-arg-examples={}", resource.display());
    }
}
