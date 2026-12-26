//! What one work changed and what proves it: the answers of `ork result`, `ork diff` and `ork loose`.
use serde::Deserialize;

use super::{call, parse, small};
use crate::model::{Before, Finding, Record, Runs, Tried};
use crate::ork::{Call, Trouble};

pub fn result_call(id: u32) -> Call {
    call(&["result", &format!("L{id}")])
}

pub fn diff_call(id: u32) -> Call {
    call(&["diff", &format!("L{id}")])
}

pub fn loose_call(id: u32) -> Call {
    call(&["loose", &format!("L{id}")])
}

#[derive(Deserialize)]
struct WireResult {
    files: Option<Vec<WireFile>>,
    failed_before: Option<Vec<WireBefore>>,
    tests: Option<WireTests>,
    checks: Option<Vec<WireCheck>>,
    #[serde(default)]
    claimed: WireClaimed,
}

#[derive(Deserialize)]
struct WireFile {
    path: String,
    added: Option<u32>,
    deleted: Option<u32>,
}

#[derive(Deserialize)]
struct WireBefore {
    kind: String,
    name: Option<String>,
}

#[derive(Deserialize)]
struct WireTests {
    passed: u32,
    failed: u32,
}

#[derive(Deserialize)]
struct WireCheck {
    name: String,
    result: String,
}

#[derive(Deserialize, Default)]
struct WireClaimed {
    #[serde(default)]
    reviews: Vec<WireReview>,
}

#[derive(Deserialize)]
struct WireReview {
    findings: Vec<serde::de::IgnoredAny>,
    passed_later: bool,
}

#[derive(Deserialize)]
struct WireDiff {
    diff: Option<String>,
    missing: Option<u64>,
}

#[derive(Deserialize)]
struct WireLoose {
    pieces: Option<Vec<WirePiece>>,
}

#[derive(Deserialize)]
struct WirePiece {
    file: String,
    lines: (u32, u32),
    result: Option<String>,
    #[serde(default)]
    tests: Vec<String>,
}

/// `diff` and `loose` are the answers to the other two calls, where this ork has them.
pub fn record(result: &str, diff: Option<&str>, loose: Option<&str>) -> Result<Record, Trouble> {
    let result: WireResult = parse(result)?;
    let diff: Option<WireDiff> = diff.map(parse).transpose()?;
    // It has no format of its own.
    let loose: Option<WireLoose> = loose.and_then(|text| serde_json::from_str(text).ok());
    let reviews = &result.claimed.reviews;
    let files = result.files.into_iter().flatten();
    let before = result.failed_before.into_iter().flatten();
    let checks = result.checks.into_iter().flatten();
    let pieces = loose.and_then(|l| l.pieces).into_iter().flatten();
    Ok(Record {
        files: files.map(|f| (f.path, f.added.zip(f.deleted))).collect(),
        failed_before: before.map(what_failed).collect(),
        tests: result.tests.map(|t| Runs {
            passed: t.passed,
            failed: t.failed,
        }),
        checks: checks.map(|c| (c.name, has_passed(&c.result))).collect(),
        found: reviews.iter().map(|r| r.findings.len()).sum(),
        passed_later: reviews.last().is_some_and(|r| r.passed_later),
        missing: diff.as_ref().and_then(|d| d.missing).unwrap_or(0),
        patch: diff.and_then(|d| d.diff),
        pieces: pieces.filter_map(tried).collect(),
    })
}

fn what_failed(before: WireBefore) -> Before {
    match before.kind.as_str() {
        "test" | "hidden" => Before::Test,
        _ => Before::Command(before.name.unwrap_or_default()),
    }
}

/// In the words of GitHub, where a check that had nothing to do is no failure.
fn has_passed(result: &str) -> bool {
    matches!(result, "SUCCESS" | "NEUTRAL" | "SKIPPED")
}

/// None for a piece of which ork does not know whether a test falls without it.
fn tried(piece: WirePiece) -> Option<Tried> {
    let held = match piece.result.as_deref()? {
        "held" => true,
        "loose" => false,
        _ => return None,
    };
    Some(Tried {
        file: piece.file,
        lines: piece.lines,
        held,
        tests: piece.tests,
    })
}

#[derive(Deserialize)]
pub(super) struct WireFinding {
    at: f64,
    #[serde(default)]
    text: String,
    file: Option<String>,
    #[serde(default, deserialize_with = "small")]
    line: Option<u32>,
    #[serde(default)]
    repaired: Option<f64>,
}

pub(super) fn finding(found: WireFinding) -> Finding {
    Finding {
        at: found.at,
        text: found.text,
        place: found.file.zip(found.line),
        repaired: found.repaired,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RESULT: &str = r#"{"format":1,"id":412,"title":"t","issue":754,"pr":766,"state":"done",
        "base":"a","head":"b",
        "files":[{"path":"a.py","added":2,"deleted":1},{"path":"b.png","added":null,"deleted":null}],
        "failed_before":[{"kind":"accept","name":"python3 tests.py"},{"kind":"hidden","name":null}],
        "tests":{"unit":7,"passed":4310,"failed":0,"skipped":3},
        "checks":[{"name":"cli","result":"SUCCESS","started":null,"ended":null,"link":null},
                  {"name":"lint","result":"FAILURE"}],
        "claimed":{"reviews":[{"unit":5,"findings":[{"id":"F1","text":"x"}],"passed_later":true}]},
        "not_recorded":[]}"#;

    #[test]
    fn what_proves_a_work_is_read() {
        let diff = r#"{"format":1,"id":412,"file":null,"diff":"diff --git","missing":9}"#;
        let loose = r#"{"loop":412,"done":false,"pieces":[
            {"file":"a.py","lines":[8,10],"result":"loose","tests":[],"why":""},
            {"file":"a.py","lines":[20,20],"result":"held","tests":["t.py::test_a"],"why":""},
            {"file":"a.py","lines":[30,31],"result":"unclear","tests":[],"why":"time"},
            {"file":"a.py","lines":[40,41],"result":null,"tests":[],"why":""}]}"#;
        let record = record(RESULT, Some(diff), Some(loose)).unwrap();
        assert_eq!(record.files[0], ("a.py".into(), Some((2, 1))));
        assert_eq!(record.files[1].1, None, "a picture has no lines");
        let command = Before::Command("python3 tests.py".into());
        assert_eq!(record.failed_before, [command, Before::Test]);
        assert_eq!(record.tests.unwrap().passed, 4310);
        assert_eq!(
            record.checks,
            [("cli".into(), true), ("lint".into(), false)]
        );
        assert_eq!((record.found, record.passed_later), (1, true));
        assert_eq!(
            (record.patch.as_deref(), record.missing),
            (Some("diff --git"), 9)
        );
        let held: Vec<bool> = record.pieces.iter().map(|p| p.held).collect();
        assert_eq!(held, [false, true], "only what ork knows");
    }

    #[test]
    fn what_was_not_recorded_is_missing_and_no_trouble() {
        let result = r#"{"format":1,"id":1,"files":null,"failed_before":null,"tests":null,
            "checks":null,"claimed":{"reviews":[]},"not_recorded":["files"]}"#;
        let loose = r#"{"loop":1,"done":false,"pieces":null}"#;
        let none = r#"{"format":1,"id":1,"diff":null,"missing":null}"#;
        assert_eq!(
            record(result, Some(none), Some(loose)),
            Ok(Record::default())
        );
        assert_eq!(record(result, None, None), Ok(Record::default()));
        let later = RESULT.replace("\"format\":1", "\"format\":2");
        assert_eq!(record(&later, None, None), Err(Trouble::NewFormat));
    }
}
