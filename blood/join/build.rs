//! Links the painter. With `ORK_PAINT_DIR` it takes the ready `liborkpaint.a` that `build.sh` made,
//! and no Blood compiler is needed. Without it, it builds the painter with the compiler `ORK_BLOOD`.
use std::path::{Path, PathBuf};
use std::{env, fs, process::Command};

fn main() {
    for name in ["ORK_PAINT_DIR", "ORK_BLOOD"] {
        println!("cargo:rerun-if-env-changed={name}");
    }
    let folder = match env::var_os("ORK_PAINT_DIR") {
        Some(ready) => PathBuf::from(ready),
        None => build(),
    };
    let library = folder.join("liborkpaint.a");
    assert!(library.is_file(), "{} is missing", library.display());
    println!("cargo:rerun-if-changed={}", library.display());
    println!("cargo:rustc-link-search=native={}", folder.display());
    println!("cargo:rustc-link-lib=static=orkpaint");
    println!("cargo:rustc-link-lib=m");
}

fn build() -> PathBuf {
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let blood = Path::new(&env::var_os("CARGO_MANIFEST_DIR").unwrap()).join("..");
    let compiler = env::var("ORK_BLOOD").unwrap_or_else(|_| "blood".into());
    let workspace = blood.join("workspace.blood");
    for source in [&workspace, &blood.join("painter")] {
        println!("cargo:rerun-if-changed={}", source.display());
    }
    let text = fs::read_to_string(&workspace).unwrap();
    let pinned = text
        .split("toolchain: \"")
        .nth(1)
        .and_then(|rest| rest.split('"').next())
        .expect("workspace.blood names no toolchain");
    let found = Command::new(&compiler)
        .arg("--version")
        .output()
        .expect("no Blood compiler: see blood/README.md");
    let found = String::from_utf8_lossy(&found.stdout);
    assert!(
        found.starts_with(&format!("blood {pinned} ")),
        "need Blood {pinned}, found {found}"
    );
    let done = Command::new(&compiler)
        .current_dir(&blood)
        .env("BLOOD_CPU", "generic")
        .env("BLOOD_TOOLCHAIN", "local")
        .env("BLOOD_CALLS", "off")
        .arg("--db")
        .arg(out.join("store"))
        .args(["build", "orkpaint", "--emit", "staticlib", "--opt", "3"])
        .args(["--rt-prefix", "orkpaint", "-o"])
        .arg(out.join("liborkpaint.a"))
        .status();
    assert!(
        done.is_ok_and(|s| s.success()),
        "blood build orkpaint failed"
    );
    out
}
