//! The git folders in which code changed lately, each with a guess of the command that runs its tests.
use std::path::{Path, PathBuf};
use std::time::SystemTime;

use crate::making::{Wish, same_folder};

/// So many are offered, and as many folders are looked at.
const OFFERED: usize = 5;
const LOOKED_AT: usize = 3000;
/// Folders inside of the home folder, and inside of those.
const DEEP: usize = 3;

#[derive(Clone, Debug, PartialEq)]
pub struct Folder {
    pub path: PathBuf,
    /// Whole days since something was committed, taken or put into it.
    pub days: u64,
    /// None when nothing in it says how its tests run.
    pub wish: Option<Wish>,
}

impl Folder {
    pub fn name(&self, home: &Path) -> String {
        short(&self.path, home)
    }

    /// When it changed, and what would run.
    pub fn beside(&self) -> String {
        let when = match self.days {
            0 => "changed today".into(),
            1 => "changed yesterday".into(),
            days => format!("changed {days} days ago"),
        };
        match &self.wish {
            Some(wish) => format!("{when}   {}", wish.suite),
            None => when,
        }
    }
}

/// With `~` for the home folder.
pub fn short(path: &Path, home: &Path) -> String {
    match path.strip_prefix(home) {
        Ok(rest) => format!("~/{}", rest.display()),
        Err(_) => path.display().to_string(),
    }
}

/// The newest first, without those that ork has already. Blocks.
pub fn find(home: &Path, known: &[String]) -> Vec<Folder> {
    let mut found: Vec<(SystemTime, PathBuf)> = Vec::new();
    let mut open = vec![(home.to_owned(), 0)];
    let mut looked_at = 0;
    while let Some((folder, depth)) = open.pop() {
        looked_at += 1;
        if looked_at > LOOKED_AT {
            break;
        }
        // The home folder of somebody who keeps their settings in git is no project.
        if depth > 0 && folder.join(".git").is_dir() {
            found.extend(changed(&folder).map(|at| (at, folder)));
            continue;
        }
        if depth == DEEP {
            continue;
        }
        let entries = folder.read_dir().into_iter().flatten().flatten();
        for entry in entries.filter(|e| e.file_type().is_ok_and(|t| t.is_dir())) {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if !name.starts_with('.') && name != "node_modules" {
                open.push((entry.path(), depth + 1));
            }
        }
    }
    found.retain(|(_, path)| {
        !known
            .iter()
            .any(|k| same_folder(k, &path.to_string_lossy()))
    });
    found.sort_by(|a, b| b.cmp(a));
    found.truncate(OFFERED);
    let folder = |(at, path): (SystemTime, PathBuf)| Folder {
        days: at.elapsed().map_or(0, |ago| ago.as_secs() / 86_400),
        wish: guess(&path),
        path,
    };
    found.into_iter().map(folder).collect()
}

fn changed(folder: &Path) -> Option<SystemTime> {
    let when = |name: &str| {
        folder
            .join(".git")
            .join(name)
            .metadata()
            .ok()?
            .modified()
            .ok()
    };
    ["index", "HEAD", "logs/HEAD"]
        .into_iter()
        .filter_map(when)
        .max()
}

/// How projects of this kind usually run their tests.
fn guess(folder: &Path) -> Option<Wish> {
    let has = |name: &str| folder.join(name).exists();
    let says = |name: &str, words: &str| {
        let text = std::fs::read_to_string(folder.join(name));
        text.is_ok_and(|text| text.contains(words))
    };
    let (suite, setup) = match () {
        () if says("package.json", "\"test\"") => match () {
            () if has("pnpm-lock.yaml") => ("pnpm test", "pnpm install --frozen-lockfile"),
            () if has("yarn.lock") => ("yarn test", "yarn install --immutable"),
            () if has("package-lock.json") => ("npm test", "npm ci"),
            () => ("npm test", "npm install"),
        },
        () if has("Cargo.toml") => ("cargo test", ""),
        () if has("go.mod") => ("go test ./...", ""),
        () if says("Makefile", "\ntest:") => ("make test", ""),
        () if says("pyproject.toml", "pytest") || has("pytest.ini") => ("python3 -m pytest -q", ""),
        () if has("tests") && has("pyproject.toml") => ("python3 -m unittest", ""),
        () => return None,
    };
    Some(Wish {
        folder: folder.to_string_lossy().into_owned(),
        suite: suite.into(),
        setup: setup.into(),
    })
}

#[cfg(test)]
mod tests {
    use std::fs;

    use super::*;

    #[test]
    fn it_finds_projects_and_guesses_how_their_tests_run() {
        let home = std::env::temp_dir().join(format!("ork-folders-{}", std::process::id()));
        let make = |name: &str, files: &[(&str, &str)]| {
            let folder = home.join(name);
            fs::create_dir_all(folder.join(".git")).unwrap();
            fs::write(folder.join(".git/HEAD"), "ref").unwrap();
            for (file, text) in files {
                fs::write(folder.join(file), text).unwrap();
            }
        };
        make(
            "code/web",
            &[
                ("package.json", r#"{"scripts":{"test":"x"}}"#),
                ("package-lock.json", ""),
            ],
        );
        make("code/tool", &[("Cargo.toml", "")]);
        make("notes", &[]);
        make("code/web/inner", &[]);
        make(".cache/hidden", &[]);
        make("a/b/c/d", &[]);
        make("known", &[("Cargo.toml", "")]);
        let known = [home.join("known").to_string_lossy().into_owned()];
        let mut found = find(&home, &known);
        found.sort_by_key(|f| f.name(&home));
        let words: Vec<String> = found
            .iter()
            .map(|f| format!("{}: {}", f.name(&home), f.beside()))
            .collect();
        assert_eq!(
            words,
            [
                "~/code/tool: changed today   cargo test",
                "~/code/web: changed today   npm test",
                "~/notes: changed today",
            ]
        );
        assert_eq!(found[1].wish.as_ref().unwrap().setup, "npm ci");
        fs::remove_dir_all(home).unwrap();
    }
}
