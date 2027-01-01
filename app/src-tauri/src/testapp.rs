//! A test build of a branch is an app of its own, "HPC Hub Dev", beside the installed one: .github/workflows/build.yml
//! gives it another name and identifier, and builds it with HPC_HUB_TEST_APP=1. Its settings, logs and connections are
//! in folders of their own (hpc_hub/core/paths.py), and it takes no betas or quick fixes. A build of dev updates itself
//! from the dev-build release, with a key of its own.

pub const TEST_APP: bool = matches!(option_env!("HPC_HUB_TEST_APP"), Some(v) if matches!(v.as_bytes(), b"1"));

/// The app's folder name: "hpc-hub" or "HPC Hub", with test after it in a test build.
pub fn folder(windows: bool) -> &'static str {
    match (windows, TEST_APP) {
        (true, false) => "HPC Hub",
        (true, true) => "HPC Hub Dev",
        (false, false) => "hpc-hub",
        (false, true) => "hpc-hub-dev",
    }
}
