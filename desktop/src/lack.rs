//! What of the machine is short, so that ork does not begin the next step of a work.

use crate::format;
use crate::model::Time;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Room {
    Memory,
    Disk,
}

/// ork notes it once, when the wait begins. How it is now is not in its answer.
#[derive(Clone, Debug, PartialEq)]
pub struct Lack {
    pub room: Room,
    pub needs: f64,
    pub free: f64,
    pub since: Time,
}

/// So long can it well be the end of something else on the machine that the work waits for.
pub const LONG: Time = 300.;
/// With less than this no session of Claude and no test suite gets far, so it is not proposed.
const LEAST_MEMORY: f64 = 2.;
const LEAST_DISK: f64 = 5.;

impl Lack {
    fn name(&self) -> &'static str {
        match self.room {
            Room::Memory => "memory",
            Room::Disk => "disk space",
        }
    }

    /// For the list.
    pub fn brief(&self) -> String {
        format!("Waits for free {}", self.name())
    }

    pub fn words(&self) -> String {
        format!(
            "ork begins the next step only with {} of free {}. When the wait began, at {}, there {} {}.",
            gb(self.needs),
            self.name(),
            format::clock(self.since),
            if self.free < 1.05 { "was" } else { "were" },
            gb(self.free),
        )
    }

    /// What the user can do about it, for a wait that does not end soon.
    pub fn way_out(&self) -> &'static str {
        match self.room {
            Room::Memory => {
                "It goes on by itself, but only when enough memory gets free. Close programs that you do not need."
            }
            Room::Disk => {
                "It goes on by itself, but only when enough disk space gets free. ork can remove the folders of work that is merged:"
            }
        }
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
fn gb(size: f64) -> String {
    let tenths = (size.max(0.) * 10. + 1e-6).floor() / 10.;
    format!("{tenths} GB")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lack(room: Room, needs: f64, free: f64) -> Lack {
        Lack {
            room,
            needs,
            free,
            since: 0.,
        }
    }

    #[test]
    fn it_says_what_is_needed_and_what_was_there() {
        let words = lack(Room::Memory, 6., 5.96).words();
        assert!(words.contains("only with 6 GB of free memory"), "{words}");
        assert!(words.contains("there were 5.9 GB."), "{words}");
        assert!(lack(Room::Disk, 20., 3.).words().contains("disk space"));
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
