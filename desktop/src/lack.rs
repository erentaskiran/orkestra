//! Why ork does not begin the next step of a work: the machine is short of something, or it holds back
//! for another reason.

use crate::format;
use crate::model::Time;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Room {
    Memory,
    Disk,
}

/// What of the machine is short.
#[derive(Clone, Debug, PartialEq)]
pub struct Lack {
    pub room: Room,
    pub needs: f64,
    pub free: f64,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Cause {
    Room(Lack),
    /// The memory is busy, however much of it is free.
    Busy,
    /// Others go first, which is soon over.
    Turn,
    /// A reason that this window does not know, as ork says it.
    Other(String),
}

/// ork begins no step of a work for now.
#[derive(Clone, Debug, PartialEq)]
pub struct Held {
    pub cause: Cause,
    /// What the runner found when it last looked, or only what it noted once for this work.
    pub is_last_look: bool,
    /// Since when it has held work back without a break. None when that is not known: a note says
    /// what was short then, but not for how long.
    pub since: Option<Time>,
}

/// So long can it well be the end of something else on the machine that the work waits for.
pub const LONG: Time = 300.;
/// With less than this no session of Claude and no test suite gets far, so it is not proposed.
const LEAST_MEMORY: f64 = 2.;
const LEAST_DISK: f64 = 5.;

impl Held {
    /// For the list.
    pub fn brief(&self) -> String {
        match &self.cause {
            Cause::Room(lack) => format!("Waits for free {}", lack.name()),
            Cause::Busy => "Waits until memory is less busy".into(),
            Cause::Turn => "Waits for its turn".into(),
            Cause::Other(_) => "Waits for room to run".into(),
        }
    }

    /// The reason in whole sentences, with the time as far as it is certain.
    pub fn words(&self, now: Time) -> String {
        let begin = match self.since {
            Some(at) => format!("ork has held work back since {}.", format::moment(at, now)),
            None if self.is_last_look => "ork holds work back.".into(),
            None => String::new(),
        };
        let why = match &self.cause {
            Cause::Room(lack) if self.is_last_look => format!(
                "It begins a step only with {} of free {}, and when it last looked there {} {}.",
                gb(lack.needs),
                lack.name(),
                lack.verb(),
                gb(lack.free),
            ),
            Cause::Room(lack) => lack.noted(),
            Cause::Busy => "The memory of this machine is too busy for another step.".into(),
            Cause::Turn => "It begins only a few steps at a time.".into(),
            Cause::Other(why) if why.is_empty() => "It gives no reason.".into(),
            Cause::Other(why) => format!("It says: {}.", why.trim_end_matches('.')),
        };
        format!("{begin} {why}").trim_start().to_string()
    }

    /// Whether it has lasted so long that somebody should know.
    pub fn is_long(&self, now: Time) -> bool {
        let long = self.since.is_some_and(|at| now - at >= LONG);
        long && self.cause != Cause::Turn
    }

    /// What the user can do about it, for a wait that does not end soon. A work in the queue may wait
    /// for something else too, which ork does not say.
    pub fn way_out(&self, runner: bool, queued: bool) -> String {
        let (enough, act) = match &self.cause {
            Cause::Room(lack) => match lack.room {
                Room::Memory => (
                    "enough memory gets free",
                    "Close programs that you do not need.",
                ),
                Room::Disk => (
                    "enough disk space gets free",
                    "ork can remove the folders of work that is merged:",
                ),
            },
            Cause::Busy => (
                "the memory is less busy",
                "Close programs that you do not need.",
            ),
            Cause::Turn | Cause::Other(_) => ("this is over", ""),
        };
        let goes_on = match runner {
            true if queued => format!("ork starts nothing before {enough}."),
            true => format!("It goes on by itself, but only when {enough}."),
            false => format!(
                "The runner is off, so it does not go on by itself. Turn it on with Ctrl+K, “Turn the runner on…”; then it goes on when {enough}."
            ),
        };
        format!("{goes_on} {act}").trim_end().to_string()
    }

    pub fn lack(&self) -> Option<&Lack> {
        match &self.cause {
            Cause::Room(lack) => Some(lack),
            _ => None,
        }
    }
}

impl Lack {
    fn name(&self) -> &'static str {
        match self.room {
            Room::Memory => "memory",
            Room::Disk => "disk space",
        }
    }

    fn verb(&self) -> &'static str {
        if self.free < 1.05 { "was" } else { "were" }
    }

    /// For a note of ork. It does not say when that was: ork makes one piece of several waits in a
    /// row, with the start of the first and the reason of the last.
    pub fn noted(&self) -> String {
        format!(
            "ork begins a step only with {} of free {}. When it noted this, there {} {}.",
            gb(self.needs),
            self.name(),
            self.verb(),
            gb(self.free),
        )
    }

    /// The limit that would have let it begin, None when that is too little to work with.
    pub fn lower(&self) -> Option<String> {
        let (key, least) = match self.room {
            Room::Memory => ("admission.min_mem_gb", LEAST_MEMORY),
            Room::Disk => ("admission.min_disk_gb", LEAST_DISK),
        };
        let limit = self.free.floor();
        let helps = limit >= least && limit < self.needs;
        helps.then(|| format!("config-set {key} {limit}"))
    }
}

/// Never rounded up: 5.96 is not the 6 that it lacks.
pub fn gb(size: f64) -> String {
    let tenths = (size.max(0.) * 10. + 1e-6).floor() / 10.;
    format!("{tenths} GB")
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: Time = 1_798_000_000.;

    fn lack(room: Room, needs: f64, free: f64) -> Lack {
        Lack { room, needs, free }
    }

    fn held(cause: Cause, since: Option<Time>) -> Held {
        Held {
            cause,
            is_last_look: true,
            since,
        }
    }

    #[test]
    fn it_says_what_is_needed_and_what_was_there() {
        let memory = || Cause::Room(lack(Room::Memory, 6., 5.96));
        let words = held(memory(), Some(NOW - 60.)).words(NOW);
        let since = format!("back since {}. It", format::moment(NOW - 60., NOW));
        assert!(words.contains(&since), "{words}");
        assert!(words.contains("only with 6 GB of free memory"), "{words}");
        assert!(words.ends_with("there were 5.9 GB."), "{words}");
        let words = held(memory(), None).words(NOW);
        assert!(words.starts_with("ork holds work back. It begins"));
        assert!(lack(Room::Disk, 20., 3.).noted().contains("disk space"));
    }

    #[test]
    fn a_note_claims_no_time() {
        let note = Held {
            is_last_look: false,
            ..held(Cause::Room(lack(Room::Memory, 6., 3.7)), None)
        };
        let words = note.words(NOW);
        assert!(words.ends_with("there were 3.7 GB."), "{words}");
        assert!(!words.contains("since") && !words.contains("last looked"));
        assert!(!note.is_long(NOW));
    }

    #[test]
    fn other_reasons_have_words_too() {
        let words = |cause| held(cause, Some(NOW - 60.)).words(NOW);
        assert!(words(Cause::Busy).contains("too busy"));
        assert!(
            words(Cause::Other("the check failed; x.".into())).ends_with("the check failed; x.")
        );
        assert!(words(Cause::Other(String::new())).ends_with("no reason."));
        assert!(held(Cause::Busy, Some(NOW - LONG)).is_long(NOW));
        assert!(!held(Cause::Busy, Some(NOW - LONG + 1.)).is_long(NOW));
        assert!(!held(Cause::Turn, Some(NOW - 9. * LONG)).is_long(NOW));
    }

    #[test]
    fn with_the_runner_off_nothing_goes_on_by_itself() {
        for cause in [
            Cause::Room(lack(Room::Memory, 6., 3.)),
            Cause::Room(lack(Room::Disk, 20., 3.)),
            Cause::Busy,
            Cause::Other("x".into()),
        ] {
            let held = held(cause, None);
            assert!(
                held.way_out(true, false)
                    .starts_with("It goes on by itself, but")
            );
            assert!(
                held.way_out(true, true)
                    .starts_with("ork starts nothing before ")
            );
            let off = held.way_out(false, false);
            assert!(off.starts_with("The runner is off") && off.contains("Ctrl+K"));
            assert!(!off.contains("It goes on by itself"), "{off}");
        }
    }

    #[test]
    fn a_lower_limit_is_proposed_only_when_it_helps() {
        let lower = |room, needs, free| lack(room, needs, free).lower();
        let line = lower(Room::Memory, 6., 3.7).unwrap();
        assert_eq!(line, "config-set admission.min_mem_gb 3");
        assert_eq!(lower(Room::Memory, 6., 1.9), None);
        let line = lower(Room::Disk, 20., 12.3).unwrap();
        assert_eq!(line, "config-set admission.min_disk_gb 12");
        assert_eq!(lower(Room::Disk, 20., 4.), None);
        assert_eq!(
            lower(Room::Memory, 2.5, 2.4).as_deref(),
            Some("config-set admission.min_mem_gb 2")
        );
    }
}
