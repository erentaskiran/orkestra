//! What the user does to a work: which command it becomes, and what came of it. Decides only;
//! starts nothing.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use crate::model::{Group, State, Work};
use crate::ork::{Call, Output, Trouble};
use crate::wire::{self, End};

/// A second click this soon after "Cancel" is the end of a double click, not a yes.
const NO_YES_BEFORE: Duration = Duration::from_millis(600);

/// How long a good outcome is shown. A bad one stays until the next action.
const GOOD_FOR: Duration = Duration::from_secs(12);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Act {
    Answer,
    /// Resume a stopped work without a word.
    Again,
    Resume,
    Pause,
    Cancel,
}

impl Act {
    pub fn doing(self) -> &'static str {
        match self {
            Act::Answer => "Sending your answer",
            Act::Again | Act::Resume => "Resuming",
            Act::Pause => "Pausing",
            Act::Cancel => "Cancelling",
        }
    }

    fn done(self) -> &'static str {
        match self {
            Act::Answer => "ork has your answer.",
            Act::Again | Act::Resume => "Resumed.",
            Act::Pause => "Paused. A step that already runs still ends.",
            Act::Cancel => "Cancelled.",
        }
    }
}

/// A text that ork does not have yet, and the stop that it was written for.
#[derive(Clone, Debug, PartialEq)]
pub struct Draft {
    pub text: String,
    pub since: Option<i64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Said {
    pub good: bool,
    pub text: String,
    /// The words of ork, as it said them.
    pub ork: String,
    at: Instant,
}

pub struct Running {
    pub id: u32,
    pub act: Act,
    pub since: Instant,
}

#[derive(Default)]
pub struct Acts {
    drafts: HashMap<u32, Draft>,
    said: HashMap<u32, Said>,
    pub running: Option<Running>,
    /// Works with a finished action, and the number of the last read that is too old to show it.
    settling: HashMap<u32, u64>,
    asked_to_cancel: Option<(u32, Instant)>,
}

impl Acts {
    pub fn draft(&self, id: u32) -> Option<&Draft> {
        self.drafts.get(&id)
    }

    pub fn write(&mut self, work: &Work, text: &str) {
        if text.is_empty() {
            self.drafts.remove(&work.id);
            return;
        }
        let since = work.since;
        let draft = self.drafts.entry(work.id).or_insert(Draft {
            text: String::new(),
            since,
        });
        draft.text = text.to_string();
    }

    pub fn discard(&mut self, id: u32) {
        self.drafts.remove(&id);
    }

    /// Whether the text was written for an earlier stop of this work.
    pub fn is_for_an_earlier_stop(&self, work: &Work) -> bool {
        let draft = self.drafts.get(&work.id);
        draft.is_some_and(|d| d.since != work.since && !d.text.trim().is_empty())
    }

    /// The user has seen the new stop and wants the same text for it.
    pub fn keep_for_this_stop(&mut self, work: &Work) {
        if let Some(draft) = self.drafts.get_mut(&work.id) {
            draft.since = work.since;
        }
    }

    pub fn is_offered(work: &Work, act: Act) -> bool {
        match act {
            Act::Answer => work.group() == Group::You,
            Act::Again => work.group() == Group::You && !work.stop.as_ref().is_some_and(|s| s.asks),
            Act::Resume => work.state == State::Paused,
            Act::Pause => work.group() == Group::Running,
            Act::Cancel => work.group() != Group::Finished,
        }
    }

    /// Whether nothing stands in the way of `act` now.
    pub fn is_ready(&self, work: &Work, act: Act) -> bool {
        let written = self.drafts.get(&work.id);
        let written = written.is_some_and(|d| !d.text.trim().is_empty());
        let fits = match act {
            Act::Answer => written && work.since.is_some() && !self.is_for_an_earlier_stop(work),
            Act::Again | Act::Resume => work.since.is_some(),
            _ => true,
        };
        fits && Self::is_offered(work, act)
            && self.running.is_none()
            && !self.settling.contains_key(&work.id)
    }

    /// The command for `act`, and from now on it runs. None when it is not ready, so a second click
    /// starts nothing.
    pub fn begin(&mut self, work: &Work, act: Act, now: Instant) -> Option<Call> {
        if !self.is_ready(work, act) {
            return None;
        }
        let id = work.id;
        let call = match act {
            Act::Answer => {
                let draft = self.drafts.get(&id)?;
                wire::answer_call(id, draft.since?, draft.text.trim().to_string())
            }
            Act::Again | Act::Resume => wire::resume_call(id, work.since?),
            Act::Pause => wire::pause_call(id),
            Act::Cancel => wire::cancel_call(id),
        };
        self.said.remove(&id);
        self.asked_to_cancel = None;
        self.running = Some(Running {
            id,
            act,
            since: now,
        });
        Some(call)
    }

    /// Takes the outcome. `started` is the number of the last read that was started before now.
    pub fn end(&mut self, got: Result<Output, Trouble>, started: u64, now: Instant) -> Option<u32> {
        let Running { id, act, .. } = self.running.take()?;
        let mut good = false;
        let (text, ork) = match got {
            Ok(out) => {
                let said = format!("{}\n{}", out.stdout.trim(), out.stderr.trim());
                let said = said.trim().to_string();
                match out.code.map(wire::end_of_action) {
                    Some(End::Done) => {
                        good = true;
                        (
                            act.done(),
                            if act == Act::Cancel {
                                said
                            } else {
                                String::new()
                            },
                        )
                    }
                    Some(End::Refused) => ("ork refused this, and nothing was changed.", said),
                    Some(End::Failed) => ("This did not work.", said),
                    None => (
                        "ork was stopped while it did this. The state above is read again and shows whether it worked.",
                        said,
                    ),
                }
            }
            Err(trouble) => (
                "ork was not started, and nothing was changed.",
                format!("{}. {}", trouble.title(), trouble.what_to_do()),
            ),
        };
        if good && act == Act::Answer {
            self.drafts.remove(&id);
        }
        self.settling.insert(id, started);
        let text = text.to_string();
        self.said.insert(
            id,
            Said {
                good,
                text,
                ork,
                at: now,
            },
        );
        good.then_some(id)
    }

    /// A read with this number is shown now.
    pub fn seen(&mut self, shown: u64) {
        self.settling.retain(|_, &mut old| shown <= old);
    }

    pub fn said(&self, id: u32, now: Instant) -> Option<&Said> {
        let said = self.said.get(&id)?;
        let fresh = now.saturating_duration_since(said.at) < GOOD_FOR;
        (!said.good || fresh).then_some(said)
    }

    pub fn is_running(&self, id: u32) -> Option<&Running> {
        self.running.as_ref().filter(|r| r.id == id)
    }

    pub fn ask_to_cancel(&mut self, work: &Work, now: Instant) {
        if self.is_ready(work, Act::Cancel) && !self.asks_to_cancel(work.id) {
            self.asked_to_cancel = Some((work.id, now));
        }
    }

    pub fn asks_to_cancel(&self, id: u32) -> bool {
        self.asked_to_cancel.is_some_and(|(asked, _)| asked == id)
    }

    pub fn do_not_cancel(&mut self) {
        self.asked_to_cancel = None;
    }

    /// The yes to the question whether to cancel.
    pub fn yes_cancel(&mut self, work: &Work, now: Instant) -> Option<Call> {
        let (id, at) = self.asked_to_cancel?;
        if id != work.id || now.saturating_duration_since(at) < NO_YES_BEFORE {
            return None;
        }
        self.begin(work, Act::Cancel, now)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::tests::DAY;

    fn work(id: u32) -> Work {
        let day = wire::day(DAY).unwrap();
        day.works.into_iter().find(|w| w.id == id).unwrap()
    }

    fn ended(code: i32, stderr: &str) -> Result<Output, Trouble> {
        Ok(Output {
            code: Some(code),
            stdout: String::new(),
            stderr: stderr.into(),
        })
    }

    #[test]
    fn a_double_click_sends_one_answer() {
        let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
        assert_eq!(acts.begin(&asks, Act::Answer, t), None);
        acts.write(&asks, "  \n");
        assert_eq!(acts.begin(&asks, Act::Answer, t), None);
        acts.write(&asks, " Take (a). \n");
        let call = acts.begin(&asks, Act::Answer, t).unwrap();
        assert_eq!(call.stdin.as_deref(), Some("Take (a)."));
        assert_eq!(acts.begin(&asks, Act::Answer, t), None);
        assert_eq!(acts.end(ended(0, ""), 5, t), Some(377));
        assert_eq!(acts.draft(377), None);
        acts.write(&asks, "Take (a).");
        assert_eq!(
            acts.begin(&asks, Act::Answer, t),
            None,
            "the old question is still shown"
        );
        acts.seen(5);
        assert_eq!(
            acts.begin(&asks, Act::Answer, t),
            None,
            "that read began before the end"
        );
        acts.seen(6);
        assert!(acts.begin(&asks, Act::Answer, t).is_some());
    }

    #[test]
    fn a_refusal_keeps_the_text_and_a_new_question_needs_a_new_yes() {
        let (mut acts, mut asks, t) = (Acts::default(), work(377), Instant::now());
        acts.write(&asks, "yes");
        acts.begin(&asks, Act::Answer, t).unwrap();
        assert_eq!(acts.end(ended(3, "REFUSED: L377 has moved"), 1, t), None);
        let said = acts.said(377, t + Duration::from_secs(9999)).unwrap();
        assert!(!said.good && said.ork.contains("has moved"));
        assert_eq!(acts.draft(377).unwrap().text, "yes");
        asks.since = Some(1);
        acts.seen(2);
        assert!(acts.is_for_an_earlier_stop(&asks));
        assert_eq!(acts.begin(&asks, Act::Answer, t), None);
        acts.write(&asks, "yes and");
        assert_eq!(
            acts.begin(&asks, Act::Answer, t),
            None,
            "typing on is no yes"
        );
        acts.keep_for_this_stop(&asks);
        let call = acts.begin(&asks, Act::Answer, t).unwrap();
        assert_eq!(call.args.last().unwrap(), "1");
    }

    #[test]
    fn every_other_end_keeps_the_text_too() {
        let killed = Ok(Output {
            code: None,
            stdout: String::new(),
            stderr: String::new(),
        });
        for got in [
            ended(1, "x"),
            ended(2, "x"),
            ended(65, "x"),
            killed,
            Err(Trouble::Missing),
        ] {
            let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
            acts.write(&asks, "yes");
            acts.begin(&asks, Act::Answer, t).unwrap();
            assert_eq!(acts.end(got, 1, t), None);
            assert_eq!(acts.draft(377).unwrap().text, "yes");
            assert!(!acts.said(377, t).unwrap().good);
        }
    }

    #[test]
    fn cancel_asks_first_and_a_double_click_is_no_yes() {
        let (mut acts, runs, t) = (Acts::default(), work(388), Instant::now());
        assert_eq!(acts.yes_cancel(&runs, t), None);
        acts.ask_to_cancel(&runs, t);
        assert_eq!(acts.yes_cancel(&runs, t + Duration::from_millis(300)), None);
        assert_eq!(
            acts.yes_cancel(&work(377), t + Duration::from_secs(1)),
            None
        );
        let call = acts.yes_cancel(&runs, t + Duration::from_secs(1)).unwrap();
        assert_eq!(call.args, ["loop", "cancel", "L388"]);
        assert!(!acts.asks_to_cancel(388));
    }

    #[test]
    fn each_state_offers_what_ork_takes() {
        let offers = |id| {
            let all = [
                Act::Answer,
                Act::Again,
                Act::Resume,
                Act::Pause,
                Act::Cancel,
            ];
            all.map(|a| Acts::is_offered(&work(id), a) as u8)
        };
        assert_eq!(offers(377), [1, 0, 0, 0, 1], "a question");
        assert_eq!(offers(380), [1, 1, 0, 0, 1], "a red stop");
        assert_eq!(offers(388), [0, 0, 0, 1, 1], "running");
        assert_eq!(offers(389), [0, 0, 0, 0, 1], "queued");
        assert_eq!(offers(385), [0, 0, 1, 0, 1], "paused");
        assert_eq!(offers(369), [0, 0, 0, 0, 0], "done");
    }

    #[test]
    fn drafts_belong_to_their_work() {
        let mut acts = Acts::default();
        acts.write(&work(377), "one");
        acts.write(&work(380), "two");
        assert_eq!(acts.draft(377).unwrap().text, "one");
        acts.write(&work(377), "");
        assert_eq!(acts.draft(377), None);
        assert_eq!(acts.draft(380).unwrap().text, "two");
    }
}
