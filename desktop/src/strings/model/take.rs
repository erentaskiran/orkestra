//! Takes the events of the feed into a work: units and stages, deeds, edits, tests and what they prove.
use std::sync::Arc;

use super::super::diff::{Side, hunks};
use super::super::event::{Event, Kind};
use super::super::source::{LineId, NEVER, Source};
use super::*;

impl Work {
    pub(super) fn take(&mut self, event: Event) {
        let at = event.at.unwrap_or_else(|| self.last());
        match event.kind {
            Kind::Unit if event.is == "start" => self.begin(event, at),
            Kind::Unit => self.finish(&event, at),
            Kind::Call => self.call(event, at),
            Kind::Done => self.done(&event, at),
            Kind::Test => self.tested(&event, at),
            Kind::Say => self.said.push((at, event.text.as_str().into())),
            Kind::Gap => self.lose_sight(),
            Kind::Hello | Kind::End | Kind::Other => return,
        }
        self.edition += 1;
    }

    fn begin(&mut self, event: Event, at: Time) {
        // The feed says it again when it was read from the middle.
        if self.units.iter().any(|u| u.name == event.unit) {
            return;
        }
        if self.units.is_empty() {
            self.legs.clear();
        }
        let stage = Stage::of(&event.role);
        if let Some(stage) = stage {
            self.enter(stage, at);
        }
        // ork does not record each run of its tests. That it goes on to the review says that they passed.
        let goes_on = matches!(&*event.role, "review" | "acceptance" | "land" | "trial");
        if let Some((covers, end)) = self.in_check.take().filter(|_| goes_on) {
            self.pass(covers, end);
        }
        if event.role == "review" {
            self.in_review = Some(at);
        } else if matches!(event.role.as_str(), "acceptance" | "land" | "trial") {
            if let Some(covers) = self.in_review.take() {
                self.prove(Proof::Reviewed, covers, at);
            }
        } else if stage.is_some_and(|s| s <= Stage::Build) {
            self.in_review = None;
        }
        self.units.push(Unit {
            name: event.unit,
            role: event.role,
            start: at,
            end: NEVER,
            red: false,
            ran: false,
        });
    }

    fn enter(&mut self, stage: Stage, at: Time) {
        if let Some(leg) = self.legs.last_mut() {
            if leg.stage == stage {
                leg.end = NEVER;
                return;
            }
            leg.end = at;
            let back = stage < leg.stage && stage != Stage::Attack;
            let from = leg.stage;
            if back {
                self.hits.push(Hit {
                    at,
                    blow: Blow::SentBack(from),
                    lines: Vec::new(),
                });
            }
        }
        self.legs.push(Leg {
            stage,
            start: at,
            end: NEVER,
        });
    }

    fn finish(&mut self, event: &Event, at: Time) {
        let Some(unit) = self.units.iter_mut().rfind(|u| u.name == event.unit) else {
            return;
        };
        unit.end = at;
        let ok = event.outcome.as_deref() == Some("ok");
        let checks = matches!(unit.role.as_str(), "verify" | "trial" | "proofs");
        let proves = ok && checks && unit.ran && !unit.red;
        let unsaid = ok && unit.role == "verify" && !unit.ran;
        let failed_review = unit.role == "review" && !ok;
        let start = unit.start;
        if proves {
            self.pass(start, at);
        }
        self.in_check = unsaid.then_some((start, at));
        if failed_review {
            self.in_review = None;
        }
        if let Some(leg) = self.legs.last_mut() {
            leg.end = at;
        }
    }

    /// ork has run its tests on all that stood at `start`, and none failed.
    fn pass(&mut self, start: Time, end: Time) {
        self.prove(Proof::Checked, start, end);
        let open = self.breaks.iter_mut();
        let open = open.filter(|b| b.to == NEVER && b.from <= start);
        open.for_each(|broken| broken.to = end);
    }

    /// The lines born until `covers` have this proof from `at` on. A run that ended later but began
    /// earlier than another one proves nothing new. They may come in any order: ork tells of a merge
    /// before the events that led to it are read.
    pub(super) fn prove(&mut self, proof: Proof, covers: Time, at: Time) {
        for step in &mut self.passed[1..=proof as usize] {
            let place = step.partition_point(|p| p.at <= at);
            if step[..place].last().is_some_and(|p| p.covers >= covers) {
                continue;
            }
            let needless = step[place..].partition_point(|p| p.covers <= covers);
            step.splice(place..place + needless, [Passed { covers, at }]);
        }
    }

    /// Something is missing here, so nobody knows whether an act still goes on.
    fn lose_sight(&mut self) {
        let open = self.acts.iter_mut().filter(|a| a.end == NEVER);
        open.for_each(|act| act.end = act.start);
    }

    fn call(&mut self, event: Event, at: Time) {
        let deed = match event.deed.as_str() {
            "read" | "find" => Deed::Read,
            "edit" => Deed::Edit,
            "run" => Deed::Run,
            _ => Deed::Other,
        };
        let what = event.path.or(event.aim).or(event.cmd).or(event.what);
        let what = what.or(event.closed.is_some().then(|| HIDDEN.into()));
        self.acts.push(Act {
            deed,
            what: first_line(&what.unwrap_or_default()),
            start: at,
            end: NEVER,
            tests: None,
            id: event.id,
        });
    }

    fn role(&self, unit: &str) -> &str {
        let unit = self.units.iter().rfind(|u| u.name == unit);
        unit.map_or("", |u| &u.role)
    }

    fn done(&mut self, event: &Event, at: Time) {
        let act = self.acts.iter_mut().rfind(|a| a.id == event.id);
        let Some(act) = act else {
            return;
        };
        act.end = at;
        let (path, edits) = (act.what.clone(), act.deed == Deed::Edit);
        // Those that attack or review a work write in a copy of it, and a path from the root or the
        // home is outside of the work.
        let own = matches!(
            self.role(&event.unit),
            "brief" | "red" | "contract" | "green"
        );
        if !own || path.starts_with(['/', '~']) || path.is_empty() || event.ok == Some(false) {
            return;
        }
        match &event.diff {
            Some(diff) => self.edit(path, diff, event, at),
            // A picture, or something else without lines.
            None if edits => {
                let place = self.source(path);
                self.sources[place].blind.get_or_insert(at);
            }
            None => {}
        }
    }

    /// A line that the user has let in. It stands from now on, before its agent has written it.
    pub fn let_in(&mut self, path: &str, text: &str, at: Time) -> LineId {
        let place = self.source(path.into());
        let id = self.lines.len() as LineId;
        self.lines.push(Line::let_in(text, at));
        self.sources[place].order.push(id);
        self.let_in.push(id);
        self.edition += 1;
        id
    }

    /// The user has taken it back, or the agent has written in this file itself.
    pub fn take_out(&mut self, id: LineId) {
        self.let_in.retain(|i| *i != id);
        self.sources
            .iter_mut()
            .for_each(|s| s.order.retain(|i| *i != id));
        self.edition += 1;
    }

    /// The place of a file, which is new when nobody has edited it before.
    fn source(&mut self, path: Arc<str>) -> usize {
        if let Some(place) = self.sources.iter().position(|s| s.path == path) {
            return place;
        }
        // The tests stand below the code that they check.
        let is_test = path.contains("test");
        let new = self.sources.len();
        let place = match is_test {
            true => new,
            false => self
                .reading
                .partition_point(|i| !self.sources[*i].path.contains("test")),
        };
        self.reading.insert(place, new);
        self.sources.push(Source::new(path));
        new
    }

    fn edit(&mut self, path: Arc<str>, diff: &str, event: &Event, at: Time) {
        let cut = event.left.is_some_and(|n| n > 0);
        let place = self.source(path);
        for id in self.let_in.clone() {
            if self.sources[place].order.contains(&id) {
                self.take_out(id);
            }
        }
        let first_new = self.lines.len();
        let hunks = hunks(diff, cut);
        for (i, hunk) in hunks.iter().enumerate() {
            let shown = |side| {
                let rows = hunks.iter().flat_map(|h| &h.rows);
                rows.filter(|(s, _)| *s == side).count() as u32
            };
            let unread = match cut && i + 1 == hunks.len() {
                true => event.add.unwrap_or(0).saturating_sub(shown(Side::New)),
                false => 0,
            };
            self.sources[place].change(&mut self.lines, hunk, at, unread);
        }
        for id in first_new..self.lines.len() {
            if let Some(name) = test_name(&self.lines[id].text) {
                let ids = self.tests.entry(name.to_owned()).or_default();
                ids.push(id as LineId);
            }
        }
    }

    fn tested(&mut self, event: &Event, at: Time) {
        let by_ork = event.by == "ork";
        let mut act = self.acts.iter_mut().rfind(|a| a.id == event.id);
        if let Some(act) = &mut act {
            act.tests = Some((event.ran, event.bad));
        }
        let start = act.as_ref().map_or(at, |a| a.start);
        let role = self.role(&event.unit).to_owned();
        if by_ork {
            if let Some(unit) = self.units.iter_mut().rfind(|u| u.name == event.unit) {
                unit.ran |= event.ran > 0;
                unit.red |= event.bad > 0;
            }
        } else if event.bad == 0 && event.ran > 0 && role == "green" {
            self.prove(Proof::Tried, start, at);
        }
        // A new test has to fail before the code is there, and an attack breaks things on purpose.
        let matters = match by_ork {
            true => matches!(role.as_str(), "verify" | "trial" | "proofs"),
            false => role == "green",
        };
        if matters {
            self.judge(event, at);
        }
    }

    fn judge(&mut self, event: &Event, at: Time) {
        let names: Vec<&str> = event.names.iter().map(|n| short_name(n)).collect();
        // The feed names at most 20 tests. What it left out may still fail.
        let all_named = event.bad as usize <= event.names.len();
        if event.ran > 0 && all_named {
            for broken in self.breaks.iter_mut().filter(|b| b.to == NEVER) {
                let name = test_name(&self.lines[broken.line as usize].text);
                if name.is_none_or(|n| !names.contains(&n)) {
                    broken.to = at;
                }
            }
        }
        if event.bad == 0 {
            return;
        }
        let mut hit = Vec::new();
        for name in names {
            let ids = self.tests.get(name).into_iter().flatten();
            hit.extend(ids.filter(|&&id| self.lines[id as usize].stands(at)));
        }
        for &line in &hit {
            let known = self.breaks.iter().any(|b| b.line == line && b.to == NEVER);
            if !known {
                self.breaks.push(Break {
                    line,
                    from: at,
                    to: NEVER,
                });
            }
        }
        self.hits.push(Hit {
            at,
            blow: Blow::Tests {
                bad: event.bad,
                ran: event.ran,
            },
            lines: hit,
        });
    }
}

/// What the feed itself writes in the place of a text that must not be seen.
const HIDDEN: &str = "[hidden]";

impl Work {
    /// Finds the lines that the reviews have named.
    pub(super) fn point_out(&mut self) {
        self.bugs.clear();
        for (place, finding) in self.facts.findings.iter().enumerate() {
            let Some((path, line)) = &finding.place else {
                continue;
            };
            let source = self.sources.iter().find(|s| *s.path == **path);
            let mut numbered = source
                .into_iter()
                .flat_map(|s| s.numbered(&self.lines, finding.at));
            let Some((_, id)) = numbered.find(|(number, _)| number == line) else {
                continue;
            };
            self.bugs.push(Bug {
                finding: place,
                line: id,
            });
            let mut hits = self.hits.iter_mut();
            let hit = hits.find(|h| h.is_found() && h.at >= finding.at);
            if let Some(hit) = hit.filter(|h| !h.lines.contains(&id)) {
                hit.lines.push(id);
            }
        }
    }
}

fn first_line(text: &str) -> Arc<str> {
    text.trim().lines().next().unwrap_or_default().into()
}

/// `loop.test_x.Case.test_y` and `test_x.py::test_y` are `test_y`.
pub(super) fn short_name(name: &str) -> &str {
    name.rsplit(['.', ':']).next().unwrap_or(name)
}

/// The test that begins in this line of Python or Rust.
pub fn test_name(line: &str) -> Option<&str> {
    let line = line.trim_start();
    let line = line.strip_prefix("async ").unwrap_or(line);
    let name = line
        .strip_prefix("def ")
        .or_else(|| line.strip_prefix("fn "))?;
    let name = name.split('(').next()?;
    (name.contains("test") || line.starts_with("fn ")).then_some(name)
}
