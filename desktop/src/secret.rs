//! A text that must not be seen: it prints as `[hidden]`, and its memory is emptied when it goes.

use rustix::process::{DumpableBehavior, set_dumpable_behavior};
use std::fmt;
use std::ops::Deref;

const HIDDEN: &str = "[hidden]";

#[derive(Clone, PartialEq, Default)]
pub struct Secret(String);

impl Secret {
    pub fn new(text: impl Into<String>) -> Self {
        Self(text.into())
    }

    /// `text` without this secret in it. ork prints no secret; this holds even if it did.
    pub fn hide_in(&self, text: String) -> String {
        match self.0.trim() {
            "" => text,
            secret => text.replace(secret, HIDDEN),
        }
    }
}

impl Deref for Secret {
    type Target = str;

    fn deref(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(HIDDEN)
    }
}

impl Drop for Secret {
    fn drop(&mut self) {
        let mut bytes = std::mem::take(&mut self.0).into_bytes();
        bytes.fill(0);
        // Without this the compiler may leave out a write that nobody reads.
        std::hint::black_box(&bytes);
    }
}

/// While `on`, no other program of the same user can read the memory of this window, and a crash of
/// it is not written to disk.
pub fn guard_memory(on: bool) {
    let behavior = match on {
        true => DumpableBehavior::NotDumpable,
        false => DumpableBehavior::Dumpable,
    };
    set_dumpable_behavior(behavior).ok();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_does_not_print_itself() {
        let secret = Secret::new("made-up-token");
        assert_eq!(format!("{secret:?}"), HIDDEN);
        assert_eq!(format!("{:?}", Some(secret.clone())), "Some([hidden])");
        assert_eq!(&*secret, "made-up-token");
        let text = secret.hide_in("no made-up-token here".into());
        assert_eq!(text, "no [hidden] here");
        assert_eq!(Secret::new(" ").hide_in("a b".into()), "a b");
    }
}
