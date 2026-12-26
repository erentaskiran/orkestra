//! The brake: for all works or for one, notch by notch, and what is in force until the user lets go.
use std::collections::BTreeMap;

use super::hand::{Can, Order};
use super::look::HOLD;
use super::model::{Model, Time, Work};
use super::source::NEVER;

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Notch {
    GoOn,
    /// What runs goes on, and nothing new starts.
    NoNew,
    AfterStep,
    Now,
    /// One work is over for good.
    End,
}

const OF_ALL: [Notch; 4] = [Notch::GoOn, Notch::NoNew, Notch::AfterStep, Notch::Now];
const OF_ONE: [Notch; 4] = [Notch::GoOn, Notch::AfterStep, Notch::Now, Notch::End];

/// The brake while the user has it in the hand. Nothing of it is true yet.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Brake {
    /// None for all works.
    pub one: Option<u32>,
    pub notch: Notch,
}

impl Brake {
    /// It begins at its first notch, or at letting go when it is in force.
    pub fn open(one: Option<u32>, holds: &Holds) -> Self {
        let notch = match (holds.of(one), one) {
            (Some(_), _) => Notch::GoOn,
            (None, None) => Notch::NoNew,
            (None, Some(_)) => Notch::AfterStep,
        };
        Self { one, notch }
    }

    /// The notches that there are now, from the weakest on.
    pub fn notches(&self, holds: &Holds, can: Can) -> Vec<Notch> {
        let all = if self.one.is_some() { OF_ONE } else { OF_ALL };
        let there = |notch: &Notch| match notch {
            Notch::GoOn => holds.of(self.one).is_some(),
            Notch::AfterStep if self.one.is_none() => can.pause_all,
            Notch::Now => can.stop_now && (can.pause_all || self.one.is_some()),
            _ => true,
        };
        all.into_iter().filter(there).collect()
    }

    pub fn pull(&mut self, by: i32, holds: &Holds, can: Can) {
        let notches = self.notches(holds, can);
        let here = notches.iter().position(|n| *n == self.notch).unwrap_or(0);
        let last = notches.len() as i32 - 1;
        self.notch = notches[(here as i32 + by).clamp(0, last) as usize];
    }

    /// The steps that a digit chooses. Letting go is the last.
    pub fn steps(&self, holds: &Holds, can: Can) -> Vec<Notch> {
        let mut steps = self.notches(holds, can);
        steps.sort_by_key(|notch| *notch == Notch::GoOn);
        steps
    }

    pub fn takes(&self, work: u32) -> bool {
        self.one.is_none_or(|one| one == work)
    }
}

impl Notch {
    /// Beside its digit.
    pub fn step(self, one: bool) -> &'static str {
        match self {
            Self::GoOn if one => "let it go on",
            Self::GoOn => "let all go on",
            Self::NoNew => "nothing new",
            Self::AfterStep => "after the step",
            Self::Now => "now",
            Self::End => "end it",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Held {
    pub notch: Notch,
    /// The time on the line when it was pulled.
    pub at: Time,
}

#[derive(Clone, Copy, PartialEq, Debug)]
struct Ended {
    at: Time,
    clock: f64,
    sent: bool,
}

/// The brakes that are in force.
#[derive(Clone, Default, PartialEq, Debug)]
pub struct Holds {
    pub all: Option<Held>,
    one: BTreeMap<u32, Held>,
    ended: BTreeMap<u32, Ended>,
}

impl Holds {
    pub fn of(&self, one: Option<u32>) -> Option<Held> {
        match one {
            Some(work) => self.one.get(&work).copied(),
            None => self.all,
        }
    }

    pub fn ended(&self, work: u32, at: Time) -> bool {
        self.ended_at(work).is_some_and(|end| end <= at)
    }

    pub fn ended_at(&self, work: u32) -> Option<Time> {
        self.ended.get(&work).map(|e| e.at)
    }

    /// Takes over what ork says. A stop that is known here already keeps its time.
    pub fn learn(&mut self, all: Option<Held>, model: &Model, now: Time) {
        if self.all.map(|h| h.notch) != all.map(|h| h.notch) {
            self.all = all;
        }
        let stands = self.all.is_some_and(|h| h.notch >= Notch::AfterStep);
        for work in &model.works {
            match work.facts.paused {
                false => _ = self.one.remove(&work.id),
                true if stands => {}
                true => {
                    let notch = Notch::AfterStep;
                    self.one.entry(work.id).or_insert(Held { notch, at: now });
                }
            }
        }
    }

    /// ork did not do it.
    pub fn forget(&mut self, one: Option<u32>) {
        match one {
            Some(work) => {
                self.one.remove(&work);
                self.ended.remove(&work);
            }
            None => self.all = None,
        }
    }

    /// Whether a work never started, because nothing new was to start.
    pub fn keeps_out(&self, work: &Work) -> bool {
        self.all
            .is_some_and(|h| work.start().is_some_and(|start| start > h.at))
    }

    /// The brake that a work stands under or is about to.
    pub fn over(&self, work: &Work) -> Option<Held> {
        let all = self.all.filter(|h| h.notch >= Notch::AfterStep);
        self.one.get(&work.id).copied().or(all)
    }

    /// A work that goes on only until its step ends.
    pub fn stops_soon(&self, work: &Work, at: Time) -> bool {
        let held = self.over(work).filter(|h| h.notch == Notch::AfterStep);
        held.is_some() && self.stands_at(work, at).is_none()
    }

    /// Since when a work stands still by the brake. None while its step goes on.
    pub fn stands_at(&self, work: &Work, at: Time) -> Option<Time> {
        if let Some(end) = self.ended_at(work.id) {
            return Some(end).filter(|end| *end <= at);
        }
        let held = self.over(work)?;
        let from = match held.notch {
            Notch::Now if work.facts.can_end != Some(false) => held.at,
            _ => step_end(work, held.at),
        };
        (from <= at).then_some(from)
    }

    /// Makes the notch true and says what can be taken back.
    pub fn set(&mut self, brake: Brake, can: Can, at: Time, clock: f64, model: &Model) -> String {
        debug_assert!(brake.notches(self, can).contains(&brake.notch));
        let held = Held {
            notch: brake.notch,
            at,
        };
        let held = Some(held).filter(|h| h.notch != Notch::GoOn);
        let Some(work) = brake.one else {
            self.all = held;
            return match held {
                Some(_) => "this stop".into(),
                None => "letting all go on".into(),
            };
        };
        let end = Ended {
            at,
            clock,
            sent: false,
        };
        match held {
            Some(held) if held.notch == Notch::End => {
                self.one.remove(&work);
                self.ended.insert(work, end);
                return format!("the end of L{work}");
            }
            Some(held) => self.one.insert(work, held),
            None => self.one.remove(&work),
        };
        debug_assert!(model.find(work).is_some());
        match held {
            Some(_) => format!("the stop of L{work}"),
            None => format!("letting L{work} go on"),
        }
    }

    /// What ork has to be told, so that what was in force before becomes this. The end of a work is
    /// not among it: that waits until nobody can take it back.
    pub fn orders_from(&self, before: &Self) -> Vec<Order> {
        let notch = |held: Option<&Held>| held.map(|h| h.notch);
        let mut orders = Vec::new();
        if notch(self.all.as_ref()) != notch(before.all.as_ref()) {
            orders.push(Order::HoldAll(notch(self.all.as_ref())));
        }
        let mut works: Vec<u32> = self.one.keys().chain(before.one.keys()).copied().collect();
        works.sort_unstable();
        works.dedup();
        for work in works.into_iter().filter(|w| !self.ended.contains_key(w)) {
            let now = notch(self.one.get(&work));
            if now != notch(before.one.get(&work)) {
                orders.push(Order::Hold(work, now));
            }
        }
        orders
    }

    pub fn due(&mut self, clock: f64) -> Vec<Order> {
        let late = self.ended.iter_mut();
        let late = late.filter(|(_, end)| !end.sent && clock - end.clock >= HOLD);
        let orders = late.map(|(work, end)| {
            end.sent = true;
            Order::End(*work)
        });
        orders.collect()
    }
}

/// When the step that runs at a time ends, as far as that is known.
fn step_end(work: &Work, at: Time) -> Time {
    let unit = work.unit(at).filter(|u| u.end > at).map(|u| u.end);
    let span = work.span(at).map(|s| s.end.unwrap_or(NEVER));
    unit.or(span.filter(|end| *end > at)).unwrap_or(at)
}

/// When the step began that runs at a time: what a work loses when it is stopped now.
pub fn step_start(work: &Work, at: Time) -> Time {
    let unit = work.unit(at).map_or(Time::NEG_INFINITY, |u| u.start);
    let span = work.span(at).map_or(Time::NEG_INFINITY, |s| s.start);
    let start = unit.max(span);
    if start.is_finite() { start } else { at }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ALL: Can = Can::all_or_nothing(true);

    #[test]
    fn it_goes_notch_by_notch_and_no_further() {
        let holds = Holds::default();
        let mut brake = Brake::open(None, &holds);
        let mut seen = vec![brake.notch];
        for _ in 0..4 {
            brake.pull(1, &holds, ALL);
            seen.push(brake.notch);
        }
        assert_eq!(
            seen,
            [
                Notch::NoNew,
                Notch::AfterStep,
                Notch::Now,
                Notch::Now,
                Notch::Now
            ]
        );
        brake.pull(-9, &holds, ALL);
        assert_eq!(brake.notch, Notch::NoNew);
        let can = Can {
            stop_now: false,
            ..ALL
        };
        brake.pull(9, &holds, can);
        assert_eq!(brake.notch, Notch::AfterStep, "ork cannot stop a step");
    }

    #[test]
    fn what_ork_holds_is_known_here() {
        let mut model = Model::default();
        for (work, paused) in [(1, true), (2, false)] {
            model.work(work).facts.paused = paused;
        }
        let mut holds = Holds::default();
        holds.learn(None, &model, 5.);
        assert_eq!(holds.of(Some(1)).map(|h| h.at), Some(5.));
        assert_eq!(holds.of(Some(2)), None);
        model.work(1).facts.paused = false;
        let notch = Notch::Now;
        holds.learn(Some(Held { notch, at: 3. }), &model, 9.);
        assert_eq!(
            (holds.of(Some(1)), holds.all.map(|h| h.at)),
            (None, Some(3.))
        );
        holds.learn(None, &model, 9.);
        assert_eq!(holds, Holds::default());
    }

    #[test]
    fn a_step_that_ork_must_not_cut_goes_on_to_its_end() {
        let mut model = Model::default();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"verify"}"#,
            r#"{"k":"unit","t":90,"u":"L1/u1","is":"end","role":"verify"}"#,
        ] {
            model.take(serde_json::from_str(event).unwrap());
        }
        let mut holds = Holds::default();
        let notch = Notch::Now;
        holds.all = Some(Held { notch, at: 50. });
        assert_eq!(holds.stands_at(model.find(1).unwrap(), 60.), Some(50.));
        model.work(1).facts.can_end = Some(false);
        assert_eq!(holds.stands_at(model.find(1).unwrap(), 60.), None);
        assert_eq!(holds.stands_at(model.find(1).unwrap(), 95.), Some(90.));
    }

    #[test]
    fn one_that_is_in_force_begins_with_letting_go() {
        let model = Model::default();
        let mut holds = Holds::default();
        let before = holds.clone();
        holds.set(Brake::open(None, &before), ALL, 50., 1., &model);
        assert_eq!(holds.all.map(|h| h.notch), Some(Notch::NoNew));
        assert_eq!(
            holds.orders_from(&before),
            [Order::HoldAll(Some(Notch::NoNew))]
        );
        assert_eq!(before.orders_from(&holds), [Order::HoldAll(None)]);
        assert_eq!(Brake::open(None, &holds).notch, Notch::GoOn);
        assert_eq!(Brake::open(Some(3), &holds).notch, Notch::AfterStep);
    }
}
