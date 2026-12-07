fn main() {
    println!("cargo:rerun-if-env-changed=LANIUS_POSTHOG_TOKEN");
    println!("cargo:rerun-if-env-changed=LANIUS_RELEASE_CHANNEL");
    println!("cargo:rerun-if-env-changed=LANIUS_RELEASE_VERSION");
    tauri_build::build()
}
