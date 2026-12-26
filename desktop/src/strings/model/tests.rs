use std::time::Instant;

use super::*;

fn told(lines: &[&str]) -> Model {
    let mut model = Model::default();
    for line in lines {
        model.take(serde_json::from_str(line).unwrap());
    }
    model
}

fn unit(n: u32, role: &str, from: u32, to: u32, inside: &[String]) -> Vec<String> {
    let mut lines = vec![format!(
        r#"{{"k":"unit","t":{from},"u":"L7/u{n}","is":"start","role":"{role}"}}"#
    )];
    lines.extend(inside.iter().cloned());
    lines.push(format!(
        r#"{{"k":"unit","t":{to},"u":"L7/u{n}","is":"end","role":"{role}","outcome":"ok","usd":1.5}}"#
    ));
    lines
}

fn edit(n: u32, at: u32, path: &str, diff: &str) -> Vec<String> {
    let diff = serde_json::to_string(diff).unwrap();
    vec![
        format!(
            r#"{{"k":"call","t":{at},"u":"L7/u{n}","id":"e{at}","do":"edit","path":"{path}"}}"#
        ),
        format!(
            r#"{{"k":"done","t":{at},"u":"L7/u{n}","id":"e{at}","do":"edit","ok":true,"diff":{diff}}}"#
        ),
    ]
}

fn run(n: u32, from: u32, to: u32, bad: u32, names: &str) -> Vec<String> {
    vec![
        format!(
            r#"{{"k":"call","t":{from},"u":"L7/u{n}","id":"r{from}","do":"run","cmd":"tests"}}"#
        ),
        format!(
            r#"{{"k":"test","t":{to},"u":"L7/u{n}","id":"r{from}","by":"agent","ran":5,"bad":{bad},"names":[{names}]}}"#
        ),
    ]
}

fn ork_ran(n: u32, at: u32, bad: u32) -> Vec<String> {
    vec![format!(
        r#"{{"k":"test","t":{at},"u":"L7/u{n}","by":"ork","ran":5,"bad":{bad},"names":[]}}"#
    )]
}

fn work(parts: Vec<Vec<String>>) -> Model {
    let lines: Vec<String> = parts.into_iter().flatten().collect();
    told(&lines.iter().map(String::as_str).collect::<Vec<_>>())
}

fn proof_of(model: &Model, text: &str, at: Time) -> Option<Proof> {
    let work = &model.works[0];
    let code = work.code(at);
    let id = code
        .lines
        .iter()
        .find(|id| &*work.lines[**id as usize].text == text)?;
    Some(work.proof(&code, *id))
}

/// Build with a claim, a check of ork, a review that sends it back, a repair, and the way to the end.
fn whole_way() -> Model {
    let first = [
        edit(1, 10, "a.py", "@@ 0 1\n+def add(a, b):\n+    return a - b"),
        run(1, 20, 25, 0, ""),
    ];
    let repair = edit(
        4,
        70,
        "a.py",
        "@@ 1 1\n def add(a, b):\n-    return a - b\n+    return a + b",
    );
    let mut model = work(vec![
        unit(1, "green", 5, 30, &first.concat()),
        unit(2, "verify", 40, 50, &ork_ran(2, 50, 0)),
        unit(3, "review", 51, 60, &[]),
        unit(4, "green", 61, 80, &repair),
        unit(5, "verify", 81, 90, &ork_ran(5, 90, 0)),
        unit(6, "review", 91, 100, &[]),
        unit(7, "acceptance", 101, 110, &[]),
        unit(8, "land", 111, 120, &[]),
    ]);
    model.work(7).tell(Facts {
        ended: Some(130.),
        merged: true,
        ..Facts::default()
    });
    model
}

#[test]
fn a_line_climbs_with_what_it_survives() {
    let model = whole_way();
    let first = |at| proof_of(&model, "def add(a, b):", at);
    assert_eq!(first(9.), None);
    assert_eq!(first(10.), Some(Proof::Written));
    assert_eq!(first(25.), Some(Proof::Tried));
    assert_eq!(first(49.), Some(Proof::Tried));
    assert_eq!(first(50.), Some(Proof::Checked));
    assert_eq!(first(100.), Some(Proof::Checked));
    assert_eq!(first(101.), Some(Proof::Reviewed));
    assert_eq!(first(130.), Some(Proof::Merged));
}

#[test]
fn a_changed_line_starts_again() {
    let model = whole_way();
    let repaired = |at| proof_of(&model, "    return a + b", at);
    assert_eq!(repaired(75.), Some(Proof::Written));
    assert_eq!(repaired(90.), Some(Proof::Checked));
    assert_eq!(repaired(101.), Some(Proof::Reviewed));
    assert_eq!(
        proof_of(&model, "    return a - b", 69.),
        Some(Proof::Checked)
    );
    assert_eq!(proof_of(&model, "    return a - b", 70.), None);
}

#[test]
fn a_review_that_sends_back_proves_nothing_and_is_a_hit() {
    let model = whole_way();
    let work = &model.works[0];
    assert_eq!(work.hits.len(), 1);
    assert_eq!(work.hits[0].blow, Blow::SentBack(Stage::Review));
    assert_eq!(work.hits[0].at, 61.);
    let stages: Vec<Stage> = work.legs.iter().map(|l| l.stage).collect();
    use Stage::*;
    assert_eq!(stages, [Build, Check, Review, Build, Check, Review, Merge]);
}

#[test]
fn the_climb_of_a_line_agrees_with_every_moment() {
    let model = whole_way();
    let work = &model.works[0];
    for at in 0..140 {
        let code = work.code(f64::from(at));
        for &id in &code.lines {
            let climb = work.climb(id);
            let steps = climb.iter().filter(|t| **t <= f64::from(at)).count();
            assert_eq!(
                work.proof(&code, id) as usize,
                steps - 1,
                "line {id} at {at}"
            );
        }
    }
}

#[test]
fn a_test_run_says_nothing_about_lines_written_while_it_ran() {
    let mut inside = run(1, 10, 30, 0, "");
    let test = inside.pop().unwrap();
    inside.extend(edit(1, 20, "a.py", "@@ 0 1\n+late"));
    inside.push(test);
    let model = work(vec![unit(1, "green", 5, 40, &inside)]);
    assert_eq!(proof_of(&model, "late", 35.), Some(Proof::Written));
}

#[test]
fn a_red_check_of_ork_is_no_proof() {
    let model = work(vec![
        unit(1, "green", 5, 30, &edit(1, 10, "a.py", "@@ 0 1\n+one")),
        unit(
            2,
            "verify",
            40,
            50,
            &[ork_ran(2, 50, 0), ork_ran(2, 50, 1)].concat(),
        ),
        unit(3, "verify", 60, 70, &[]),
    ]);
    assert_eq!(proof_of(&model, "one", 80.), Some(Proof::Written));
}

#[test]
fn a_failing_test_breaks_the_line_it_begins_in_until_it_passes() {
    let inside = [
        edit(
            1,
            10,
            "test_a.py",
            "@@ 0 1\n+def test_add(self):\n+    self.fail()",
        ),
        run(1, 20, 25, 1, r#""a.Case.test_add""#),
        run(1, 30, 35, 0, ""),
    ];
    let model = work(vec![unit(1, "green", 5, 40, &inside.concat())]);
    let work = &model.works[0];
    assert_eq!(work.broken(24.).count(), 0);
    assert_eq!(work.broken(25.).collect::<Vec<_>>(), [0]);
    assert_eq!(work.broken(35.).count(), 0);
    assert_eq!(work.hits[0].lines, [0]);
}

#[test]
fn a_new_test_may_fail_while_it_is_planned() {
    let inside = [
        edit(1, 10, "test_a.py", "@@ 0 1\n+def test_add(self):"),
        run(1, 20, 25, 1, r#""test_add""#),
    ];
    let model = work(vec![unit(1, "brief", 5, 40, &inside.concat())]);
    assert_eq!(model.works[0].broken(30.).count(), 0);
}

#[test]
fn a_line_that_no_test_holds_never_looks_proven() {
    let mut model = whole_way();
    model.work(7).keep(Record {
        pieces: vec![crate::model::Tried {
            file: "a.py".into(),
            lines: (2, 2),
            held: false,
            tests: Vec::new(),
        }],
        ..Record::default()
    });
    assert_eq!(
        proof_of(&model, "    return a + b", 140.),
        Some(Proof::Written)
    );
    assert_eq!(
        proof_of(&model, "def add(a, b):", 140.),
        Some(Proof::Merged)
    );
    let climb = model.works[0].climb(2);
    assert_eq!(climb[1..], [NEVER; 4]);
}

#[test]
fn attackers_and_files_outside_the_work_leave_no_lines() {
    let model = work(vec![
        unit(1, "challenge", 5, 30, &edit(1, 10, "a.py", "@@ 0 1\n+copy")),
        unit(2, "green", 31, 40, &edit(2, 35, "~/x.py", "@@ 0 1\n+notes")),
    ]);
    assert!(model.works[0].lines.is_empty());
}

#[test]
fn unknown_kinds_and_keys_are_no_trouble() {
    let model = told(&[
        r#"{"k":"hello","v":1}"#,
        r#"{"k":"weather","t":1,"u":"L7/u1","sun":true}"#,
        r#"{"k":"unit","t":2,"u":"L7/u1","is":"start","role":"dance","new":[1]}"#,
        r#"{"k":"done","t":3,"u":"L7/u1","id":"x","do":"read","ok":true,"lines":40}"#,
    ]);
    assert_eq!(model.works[0].units.len(), 1);
    assert!(model.works[0].legs.is_empty());
}

/// 40 works of 2 500 events each: every fifth pair is an edit of 12 lines.
fn a_busy_day() -> Model {
    let mut model = Model::default();
    for work in 0..40_u32 {
        let mut say = |line: String| {
            let line = line.replace("L7/", &format!("L{work}/"));
            model.take(serde_json::from_str(&line).unwrap());
        };
        say(unit(1, "green", 1, 2, &[]).remove(0));
        for i in 0..1250_u32 {
            let at = 10 + i * 4;
            let lines = if i % 5 == 0 {
                let rows: String = (0..12)
                    .map(|r| format!("\n+    value_{i}_{r} = {r}"))
                    .collect();
                let whole = if i % 100 == 0 { 0 } else { 1 };
                let path = format!("file_{}.py", i / 100);
                edit(1, at, &path, &format!("@@ {whole} 1{rows}"))
            } else {
                run(1, at, at + 2, 0, "")
            };
            lines.into_iter().for_each(&mut say);
        }
    }
    model
}

#[test]
fn a_question_about_any_time_is_quick() {
    let model = a_busy_day();
    let events: usize = model.works.iter().map(|w| 2 * w.acts.len()).sum();
    let lines: usize = model.works.iter().map(|w| w.lines.len()).sum();
    assert!(events >= 100_000 && lines >= 100_000, "{events} {lines}");
    let answers = (40..60).map(|i| {
        let begin = Instant::now();
        let codes: Vec<Code> = model
            .works
            .iter()
            .map(|w| w.code(f64::from(i * 80)))
            .collect();
        let took = begin.elapsed().as_secs_f64() * 1e3;
        (took, codes.iter().map(|c| c.lines.len()).sum::<usize>())
    });
    let (best, standing) = answers.min_by(|a, b| a.0.total_cmp(&b.0)).unwrap();
    println!("{lines} lines, {standing} stand, {best:.2} ms");
    // Far from the target of 1 ms, which only a release build on a free machine shows.
    assert!(best < 60., "{best} ms");
}

#[test]
fn a_work_that_is_over_since_long_goes_and_comes_back_when_somebody_looks() {
    let mut model = Model::default();
    let over = |ended| Facts {
        title: "Old".into(),
        merged: true,
        ended: Some(ended),
        ..Facts::default()
    };
    let now = 90. * 3600.;
    for (id, ago) in [(1, 25.), (2, 23.), (3, 30.)] {
        model.work(id).tell(over(now - ago * 3600.));
    }
    model.work(4).tell(Facts::default());
    model.past.over = [(1, over(now - 25. * 3600.))].into();
    let mut undecided = work(vec![unit(
        1,
        "green",
        5,
        30,
        &edit(1, 10, "a.py", "@@ 0 1\n+x = 1"),
    )]);
    undecided.works[0].tell(Facts {
        merged: false,
        ..over(now - 80. * 3600.)
    });
    model.works.append(&mut undecided.works);
    model.forget_old(now, Some(3), |w| w.id != 1);
    let ids: Vec<u32> = model.works.iter().map(|w| w.id).collect();
    assert_eq!(
        ids,
        [2, 3, 4, 7],
        "what runs, is open or waits for a choice"
    );
    let waits = model.find(7).unwrap();
    assert!(
        waits.lines.is_empty() && waits.facts.title == "Old",
        "only its facts"
    );
    model.forget_old(now, None, |_| false);
    assert!(model.find(7).is_none(), "he has put it away");
    model.bring_back(1);
    model.bring_back(9);
    assert_eq!(model.find(1).unwrap().facts.title, "Old");
    assert!(model.find(9).is_none());
}

#[test]
fn without_events_the_stages_say_how_far_the_code_has_come() {
    let span = |kind, start, end, failed| Span {
        kind,
        round: 1,
        start,
        end,
        usd: 0.,
        failed,
        why: None,
    };
    let mut model = Model::default();
    model.work(1).facts.spans = vec![
        span(Kind::Plan, 0., Some(10.), false),
        span(Kind::Build, 10., Some(20.), false),
        span(Kind::Check, 20., Some(30.), false),
        span(Kind::Build, 30., Some(40.), false),
        span(Kind::Check, 40., Some(50.), false),
        span(Kind::Review, 50., None, false),
    ];
    let climb = |at| model.works[0].climb_by_stage(at);
    assert_eq!(climb(5.), None, "there is no code");
    assert_eq!(
        climb(35.).unwrap()[..3],
        [10., NEVER, NEVER],
        "it is repaired"
    );
    assert_eq!(climb(60.).unwrap()[..4], [10., NEVER, 50., NEVER]);
}

#[test]
fn a_past_that_comes_after_the_merge_is_told_has_every_proof() {
    let mut first = whole_way();
    let facts = first.works[0].facts.clone();
    let mut model = Model::default();
    model.work(7).tell(facts);
    let edition = model.works[0].edition;
    let mut past = first.works.remove(0);
    past.facts = Facts::default();
    past.passed[4].clear();
    model.fill(past);
    assert!(model.works[0].edition > edition, "its picture is old");
    let line = |at| proof_of(&model, "def add(a, b):", at);
    assert_eq!(line(50.), Some(Proof::Checked));
    assert_eq!(line(130.), Some(Proof::Merged));

    let mut early = Work::new(7);
    early.prove(Proof::Merged, 130., 130.);
    early.prove(Proof::Checked, 40., 50.);
    early.prove(Proof::Checked, 81., 90.);
    early.prove(Proof::Checked, 30., 95.);
    let checked = early.passed[Proof::Checked as usize].iter();
    let checked: Vec<_> = checked.map(|p| (p.covers, p.at)).collect();
    assert_eq!(checked, [(40., 50.), (81., 90.), (130., 130.)]);
}

#[test]
fn a_past_fills_only_a_work_that_is_there_and_without_events() {
    let past = || whole_way().works.remove(0);
    let mut model = Model::default();
    model.fill(past());
    assert!(model.works.is_empty(), "it was forgotten meanwhile");
    model.work(7).tell(Facts::default());
    model.fill(past());
    let lines = model.works[0].lines.len();
    assert!(lines > 0);
    model.fill(past());
    assert_eq!(model.works[0].lines.len(), lines);
}

/// ork tells of its own tests only where it has recorded them.
#[test]
fn a_check_without_results_has_passed_when_the_review_follows() {
    let edits = edit(1, 10, "a.py", "@@ 0 1\n+x = 1");
    let model = |next| {
        work(vec![
            unit(1, "green", 5, 30, &edits),
            unit(2, "verify", 40, 50, &[]),
            unit(3, next, 60, 70, &[]),
        ])
    };
    let proof = |next, at| proof_of(&model(next), "x = 1", at);
    assert_eq!(proof("review", 49.), Some(Proof::Written));
    assert_eq!(proof("review", 50.), Some(Proof::Checked));
    assert_eq!(proof("green", 70.), Some(Proof::Written), "it went back");
}

#[test]
fn a_work_without_lines_keeps_the_colours_of_its_stages() {
    let span = |kind, start, end| Span {
        kind,
        start,
        end: Some(end),
        round: 1,
        usd: 0.,
        failed: false,
        why: None,
    };
    let mut model = work(vec![
        unit(1, "green", 5, 30, &[]),
        unit(2, "verify", 40, 50, &[]),
    ]);
    let facts = |ended| Facts {
        spans: vec![span(Kind::Build, 5., 30.), span(Kind::Check, 40., 50.)],
        ended,
        merged: true,
        ..Facts::default()
    };
    model.work(7).tell(facts(None));
    assert_eq!(
        model.works[0].climb_by_stage(60.),
        None,
        "a line may still come"
    );
    model.work(7).tell(facts(Some(60.)));
    assert_eq!(
        model.works[0].climb_by_stage(60.),
        Some([5., NEVER, 50., NEVER, 60.])
    );
}

#[test]
fn what_ork_has_checked_is_not_red_any_more() {
    let code = [
        edit(1, 10, "test_a.py", "@@ 0 1\n+def test_a(self):"),
        run(1, 20, 25, 1, r#""test_a""#),
    ];
    let model = work(vec![
        unit(1, "green", 5, 30, &code.concat()),
        unit(2, "verify", 40, 50, &[]),
        unit(3, "review", 60, 70, &[]),
    ]);
    let red = |at| model.works[0].broken(at).count();
    assert_eq!([red(24.), red(25.), red(49.), red(50.)], [0, 1, 1, 0]);
}
