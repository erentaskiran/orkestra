//! What he does to ork. Each act goes the same way: he prepares it, does it, can take it back for a
//! while, then it is sent, and at last ork says that it has it.
use std::collections::BTreeMap;

use super::super::ask::AskId;
use super::super::brake::Notch;
use super::super::look::HOLD;
use super::super::model::Time;
use super::super::new_work::New;
use crate::wire::Waiting;

/// What an act is about. It has at most one that is prepared and one that is done.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum On {
    Ask(AskId),
    /// What becomes of a work that has ended.
    Ended(u32),
    /// The command that the agent of a work waits for.
    Command(u32),
    /// The way out of the queue.
    Queued(u32),
    New(u32),
    /// The end of a work that runs.
    Running(u32),
}

#[derive(Clone, PartialEq, Debug)]
pub enum What {
    Answer(Give),
    Way(Way),
    EndCommand(Command),
    End,
    New(New),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Ready {
    Yes,
    /// So many steps of money.
    Steps(u32),
    No,
}

#[derive(Clone, PartialEq, Debug)]
pub enum Give {
    Ready(Ready),
    /// The numbers of the answers that he has chosen, from 0, and what they say when they are all.
    Picks(Vec<usize>, Option<String>),
    Words(String),
}

impl Give {
    /// What goes to the agent as his words.
    pub fn words(&self) -> Option<&str> {
        match self {
            Self::Words(words) | Self::Picks(_, Some(words)) => Some(words),
            _ => None,
        }
    }
}

/// What can become of a work that has ended.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Way {
    Again,
    Close,
}

/// A command that is to end.
#[derive(Clone, PartialEq, Debug)]
pub struct Command {
    /// When its call began.
    pub start: Time,
    /// ork is asked which command it is.
    pub asked: bool,
    pub waiting: Option<Waiting>,
}

/// What ork is told or asked.
#[derive(Clone, PartialEq, Debug)]
pub enum Order {
    Answer(AskId, Give),
    HoldAll(Option<Notch>),
    Hold(u32, Option<Notch>),
    End(u32),
    OutOfQueue(u32),
    Way(u32, Way),
    New(New),
    /// The command of this work, by the start that ork named.
    EndCommand(u32, String),
    /// Where an issue of this job would stand, and who could read it.
    WhereTo(String),
    /// Which command the agent of a work waits for.
    AskCommand(u32),
}

impl Order {
    /// None for a stop, which needs no time in which it is taken back, and for a question.
    pub fn on(&self) -> Option<On> {
        Some(match self {
            Self::Answer(ask, _) => On::Ask(*ask),
            Self::End(work) => On::Running(*work),
            Self::OutOfQueue(work) => On::Queued(*work),
            Self::Way(work, _) => On::Ended(*work),
            Self::New(new) => On::New(new.id),
            Self::EndCommand(work, _) => On::Command(*work),
            Self::HoldAll(_) | Self::Hold(..) | Self::WhereTo(_) | Self::AskCommand(_) => {
                return None;
            }
        })
    }

    /// As the beginning of a sentence.
    pub fn name(&self) -> String {
        match self {
            Self::Answer(ask, _) => format!("Your answer to L{}", ask.work),
            Self::HoldAll(None) => "Letting all go on".into(),
            Self::HoldAll(_) => "The stop of all works".into(),
            Self::Hold(work, None) => format!("Letting L{work} go on"),
            Self::Hold(work, _) => format!("The stop of L{work}"),
            Self::End(work) => format!("The end of L{work}"),
            Self::OutOfQueue(work) => format!("Taking L{work} out of the queue"),
            Self::Way(work, _) => format!("The new start of L{work}"),
            Self::New(_) => "The new work".into(),
            Self::EndCommand(work, _) => format!("The end of the command of L{work}"),
            Self::WhereTo(_) | Self::AskCommand(_) => "A question to ork".into(),
        }
    }

    fn of(on: On, what: &What) -> Self {
        match (on, what) {
            (On::Ask(ask), What::Answer(give)) => Self::Answer(ask, give.clone()),
            (On::Ended(work), What::Way(way)) => Self::Way(work, *way),
            (On::Command(work), What::EndCommand(command)) => {
                let started = command.waiting.as_ref().map(|w| w.started.clone());
                Self::EndCommand(work, started.unwrap_or_default())
            }
            (On::New(_), What::New(new)) => Self::New(new.clone()),
            (On::Queued(work), What::End) => Self::OutOfQueue(work),
            (On::Running(work), What::End) => Self::End(work),
            _ => unreachable!("{on:?} is never given {what:?}"),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Step {
    /// It can be taken back.
    Held,
    Sent,
    /// ork has said yes.
    Taken,
}

#[derive(Clone, PartialEq, Debug)]
pub struct Done {
    pub what: What,
    /// When he did it, on the clock of the window.
    pub at: f64,
    pub step: Step,
}

#[derive(Clone, Default, PartialEq, Debug)]
pub struct Acts {
    ready: BTreeMap<On, What>,
    done: BTreeMap<On, Done>,
}

impl Acts {
    /// Whether just this was prepared already.
    pub fn prepare(&mut self, on: On, what: What) -> bool {
        self.ready.get(&on) == Some(&what) || {
            self.ready.insert(on, what);
            false
        }
    }

    pub fn ready(&self, on: On) -> Option<&What> {
        self.ready.get(&on)
    }

    pub fn ready_mut(&mut self) -> impl Iterator<Item = (On, &mut What)> {
        self.ready.iter_mut().map(|(on, what)| (*on, what))
    }

    pub fn all_ready(&self) -> impl Iterator<Item = On> {
        self.ready.keys().copied()
    }

    pub fn unprepare(&mut self, on: On) -> Option<What> {
        self.ready.remove(&on)
    }

    /// From now on it is shown as true, and it goes out when its time is over.
    pub fn hold(&mut self, on: On, what: What, at: f64) {
        self.ready.remove(&on);
        let step = Step::Held;
        self.done.insert(on, Done { what, at, step });
    }

    /// What ork has had for long.
    pub fn know(&mut self, on: On, what: What) {
        let (at, step) = (f64::NEG_INFINITY, Step::Taken);
        self.done.insert(on, Done { what, at, step });
    }

    pub fn done(&self, on: On) -> Option<&Done> {
        self.done.get(&on)
    }

    pub fn all_done(&self) -> impl Iterator<Item = (On, &Done)> {
        self.done.iter().map(|(on, done)| (*on, done))
    }

    pub fn new_work_mut(&mut self, id: u32) -> Option<&mut New> {
        match &mut self.done.get_mut(&On::New(id))?.what {
            What::New(new) => Some(new),
            _ => None,
        }
    }

    /// Takes it back. None when it is sent already.
    pub fn undo(&mut self, on: On) -> Option<What> {
        self.take_at(on, Step::Held)
    }

    /// ork did not take it, so it is not true. None for what ork has taken long ago.
    pub fn refuse(&mut self, on: On) -> Option<What> {
        self.take_at(on, Step::Sent)
    }

    fn take_at(&mut self, on: On, step: Step) -> Option<What> {
        self.done.get(&on).filter(|done| done.step == step)?;
        self.done.remove(&on).map(|done| done.what)
    }

    pub fn take_in(&mut self, on: On) {
        if let Some(done) = self.done.get_mut(&on).filter(|d| d.step == Step::Sent) {
            done.step = Step::Taken;
        }
    }

    pub fn forget(&mut self, gone: impl Fn(On, &Done) -> bool) {
        self.done.retain(|on, done| !gone(*on, done));
    }

    /// What nobody can take back any more goes out.
    pub fn due(&mut self, clock: f64) -> Vec<Order> {
        let late = |done: &Done| done.step == Step::Held && clock - done.at >= HOLD;
        let due = self.done.iter_mut().filter(|(_, done)| late(done));
        let due = due.map(|(on, done)| {
            done.step = Step::Sent;
            Order::of(*on, &done.what)
        });
        due.collect()
    }

    /// Nothing waits for its time, and nothing is prepared for which ork may be asked something.
    pub fn is_empty(&self) -> bool {
        self.ready.is_empty() && !self.waits()
    }

    /// Something waits until its time is over.
    pub fn waits(&self) -> bool {
        self.done.values().any(|done| done.step == Step::Held)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ON: On = On::Queued(6);

    #[test]
    fn an_act_goes_one_way_and_out_once() {
        let mut acts = Acts::default();
        assert!(!acts.prepare(ON, What::End));
        assert!(acts.prepare(ON, What::End), "it was prepared");
        assert_eq!(acts.due(99.), [], "nothing happens by itself");
        acts.hold(ON, What::End, 0.);
        assert_eq!(acts.ready(ON), None);
        assert_eq!((acts.due(7.9), acts.waits()), (vec![], true));
        assert_eq!(acts.due(8.), [Order::OutOfQueue(6)]);
        assert_eq!((acts.due(9.), acts.waits()), (vec![], false));
        assert_eq!(acts.undo(ON), None, "it is sent");
        acts.take_in(ON);
        assert_eq!(acts.refuse(ON), None, "ork had said yes");
        assert_eq!(acts.done(ON).unwrap().step, Step::Taken);
    }

    #[test]
    fn only_what_is_held_comes_back_and_only_what_is_sent_is_refused() {
        let mut acts = Acts::default();
        acts.hold(ON, What::End, 0.);
        acts.take_in(ON);
        assert_eq!(acts.refuse(ON), None);
        assert_eq!(acts.undo(ON), Some(What::End));
        assert_eq!(acts.done(ON), None);
        acts.hold(ON, What::End, 0.);
        acts.due(8.);
        assert_eq!(acts.refuse(ON), Some(What::End));
        assert_eq!(acts.done(ON), None);
    }
}
