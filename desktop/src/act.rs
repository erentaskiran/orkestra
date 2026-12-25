//! What the user does to a work: which command it becomes, and what came of it. Decides only;
//! starts nothing.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};
use std::time::{Duration, Instant};

use crate::model::{Group, State, Work};
use crate::ork::{Call, Output, Trouble};
use crate::wire::{self, End};

/// A second click this soon after a question is the end of a double click, not a yes.
pub const NO_YES_BEFORE: Duration = Duration::from_millis(600);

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

/// A text that ork does not have for certain, and the stop that it was written for.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Draft {
    pub text: String,
    pub since: Option<i64>,
    /// What was sent without a clear outcome. ork may have it.
    #[serde(default)]
    pub unsure: Option<Sent>,
    /// The part that ork got before the user wrote on.
    #[serde(default)]
    pub got: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Sent {
    text: String,
    /// How often the notes of the work held this text before. None when they were not read then.
    before: Option<usize>,
}

fn times(told: &[String], text: &str) -> usize {
    told.iter().filter(|t| t.trim() == text).count()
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
    /// The draft as it was when it was sent.
    draft: Option<Draft>,
}

#[derive(Default)]
pub struct Acts {
    drafts: BTreeMap<u32, Draft>,
    /// The user's notes that ork has for the work that was read last.
    told: Option<(u32, Vec<String>)>,
    said: HashMap<u32, Said>,
    pub running: Option<Running>,
    /// Works with a finished action, and the number of the last read that is too old to show it.
    settling: HashMap<u32, u64>,
    /// The answer that is being sent, in case its end stays unclear.
    doubt: Option<Sent>,
    asked_to_cancel: Option<(u32, Instant)>,
}

impl Acts {
    pub fn new(drafts: BTreeMap<u32, Draft>) -> Self {
        Self {
            drafts,
            ..Self::default()
        }
    }

    pub fn drafts(&self) -> &BTreeMap<u32, Draft> {
        &self.drafts
    }

    /// Takes the notes that ork has from the user. Whether they settled a doubt about a text.
    pub fn notes(&mut self, id: u32, told: &[String], now: Instant) -> bool {
        self.told = Some((id, told.to_vec()));
        if self.is_running(id).is_some() {
            return false;
        }
        let Some(draft) = self.drafts.get_mut(&id) else {
            return false;
        };
        let arrived = |s: &Sent| s.before.is_some_and(|n| times(told, &s.text) > n);
        let Some(sent) = draft.unsure.take_if(|s| arrived(s)) else {
            return false;
        };
        if draft.text.trim() == sent.text {
            self.drafts.remove(&id);
        } else {
            draft.got = Some(sent.text);
        }
        let text = "ork has your answer. It stands in its notes.".into();
        let (good, ork) = (true, String::new());
        self.said.insert(
            id,
            Said {
                good,
                text,
                ork,
                at: now,
            },
        );
        true
    }

    /// Drops the drafts of work that has ended. `works` holds all that is open. Whether any went.
    pub fn forget_ended(&mut self, works: &[Work]) -> bool {
        let sending = self.running.as_ref().map(|r| r.id);
        let open = |id| {
            works
                .iter()
                .any(|w| w.id == id && w.group() != Group::Finished)
        };
        let before = self.drafts.len();
        self.drafts.retain(|&id, _| sending == Some(id) || open(id));
        self.drafts.len() < before
    }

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
            since,
            ..Draft::default()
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

    /// The user chose `act`. To cancel only asks, however often it is chosen: see `yes_cancel`.
    pub fn choose(&mut self, work: &Work, act: Act, now: Instant) -> Option<Call> {
        if act == Act::Cancel {
            self.ask_to_cancel(work, now);
            return None;
        }
        self.begin(work, act, now)
    }

    /// The command for `act`, and from now on it runs. None when it is not ready, so a second click
    /// starts nothing.
    fn begin(&mut self, work: &Work, act: Act, now: Instant) -> Option<Call> {
        if !self.is_ready(work, act) {
            return None;
        }
        let id = work.id;
        let mut sent = None;
        let call = match act {
            Act::Answer => {
                let told = self.told.as_ref().filter(|(of, _)| *of == id);
                let draft = self.drafts.get_mut(&id)?;
                let (since, text) = (draft.since?, draft.text.trim().to_string());
                sent = Some(draft.clone());
                draft.unsure = Some(Sent {
                    before: told.map(|(_, told)| times(told, &text)),
                    text: text.clone(),
                });
                self.doubt = draft.unsure.clone();
                wire::answer_call(id, since, text)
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
            draft: sent,
        });
        Some(call)
    }

    /// Takes the outcome. `started` is the number of the last read that was started before now.
    pub fn end(&mut self, got: Result<Output, Trouble>, started: u64, now: Instant) -> Option<u32> {
        let Running { id, act, draft, .. } = self.running.take()?;
        let (end, ork) = match got {
            Ok(out) => {
                let said = format!("{}\n{}", out.stdout.trim(), out.stderr.trim());
                (
                    wire::end_of_action(out.code, &out.stderr),
                    said.trim().to_string(),
                )
            }
            Err(trouble) => {
                let end = match trouble {
                    Trouble::Ended | Trouble::Slow(_) => End::Unsure,
                    _ => End::NotStarted,
                };
                let words = format!("{}. {}", trouble.title(), trouble.what_to_do());
                (end, words)
            }
        };
        let wrote_on = draft.is_some_and(|sent| self.settle_draft(id, sent, &end));
        let text = match end {
            End::Done if wrote_on => {
                "ork has your answer, but not what you wrote after you sent it."
            }
            End::Done => act.done(),
            End::Refused => "ork refused this, and nothing was changed.",
            End::NotStarted => "ork was not started, and nothing was changed.",
            End::TooOld => "This ork is too old for this, and nothing was changed. Update ork.",
            End::Unsure if act == Act::Answer => {
                "ork failed, but it may have your answer all the same. Look under “What you told ork” before you send it again."
            }
            End::Unsure => {
                "ork failed, but this may have worked all the same. The state above is read again and shows it."
            }
        };
        let good = end == End::Done;
        let ork = match (good, act) {
            (true, Act::Cancel) | (false, _) => ork,
            _ => String::new(),
        };
        self.settling.insert(id, started);
        self.said.insert(
            id,
            Said {
                good,
                text: text.to_string(),
                ork,
                at: now,
            },
        );
        good.then_some(id)
    }

    /// What becomes of the draft that was `sent`. Whether the user wrote on after an answer that ork
    /// has.
    fn settle_draft(&mut self, id: u32, sent: Draft, end: &End) -> bool {
        let text = sent.text.trim().to_string();
        if *end == End::Done {
            // The same words may answer the next question too, before the notes are read again.
            if let Some((_, told)) = self.told.as_mut().filter(|(of, _)| *of == id) {
                told.push(text.clone());
            }
            let Some(draft) = self.drafts.get_mut(&id) else {
                return false;
            };
            if draft.text.trim() == text {
                self.drafts.remove(&id);
                return false;
            }
            draft.unsure = None;
            draft.got = Some(text);
            return true;
        }
        let before = sent.unsure.clone();
        let doubt = self.doubt.take();
        let draft = self.drafts.entry(id).or_insert(sent);
        draft.unsure = if *end == End::Unsure { doubt } else { before };
        false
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

    fn ask_to_cancel(&mut self, work: &Work, now: Instant) {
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

    #[test]
    fn what_is_typed_during_a_send_stays() {
        let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
        acts.write(&asks, "Take (a).");
        acts.begin(&asks, Act::Answer, t).unwrap();
        acts.write(&asks, "Take (a). And one more thing");
        assert_eq!(acts.end(ended(0, ""), 1, t), Some(377));
        let draft = acts.draft(377).unwrap();
        assert_eq!(draft.text, "Take (a). And one more thing");
        assert_eq!(draft.got.as_deref(), Some("Take (a)."));
        assert_eq!(draft.unsure, None);
        assert!(
            acts.said(377, t)
                .unwrap()
                .text
                .contains("but not what you wrote after")
        );
    }

    #[test]
    fn a_text_that_was_wiped_during_a_send_comes_back_when_it_failed() {
        for (code, unsure) in [(3, false), (1, true)] {
            let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
            acts.write(&asks, "yes");
            acts.begin(&asks, Act::Answer, t).unwrap();
            acts.write(&asks, "");
            acts.end(ended(code, "x"), 1, t);
            let draft = acts.draft(377).unwrap();
            assert_eq!(
                (draft.text.as_str(), draft.unsure.is_some()),
                ("yes", unsure)
            );
        }
    }

    fn killed() -> Result<Output, Trouble> {
        Ok(Output {
            code: None,
            stdout: String::new(),
            stderr: String::new(),
        })
    }

    #[test]
    fn a_failure_after_the_commit_is_settled_by_the_notes() {
        let old = || "yes".to_string();
        for got in [ended(1, "x"), ended(65, "x"), killed(), Err(Trouble::Ended)] {
            let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
            acts.notes(377, &[old()], t);
            acts.write(&asks, "yes");
            acts.begin(&asks, Act::Answer, t).unwrap();
            acts.end(got, 1, t);
            assert!(acts.draft(377).unwrap().unsure.is_some());
            assert!(
                acts.said(377, t)
                    .unwrap()
                    .text
                    .contains("may have your answer")
            );
            assert!(!acts.notes(377, &[old()], t), "an older note is no proof");
            assert!(acts.draft(377).is_some());
            assert!(acts.notes(377, &[old(), old()], t));
            assert_eq!(acts.draft(377), None);
            assert!(acts.said(377, t).unwrap().good);
        }
    }

    #[test]
    fn the_same_words_to_the_question_before_are_no_proof() {
        let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
        acts.notes(377, &[], t);
        acts.write(&asks, "yes");
        acts.begin(&asks, Act::Answer, t).unwrap();
        acts.end(ended(0, ""), 1, t);
        acts.seen(2);
        acts.write(&asks, "yes");
        acts.begin(&asks, Act::Answer, t).unwrap();
        acts.end(killed(), 2, t);
        assert!(!acts.notes(377, &["yes".into()], t));
        assert!(acts.draft(377).is_some());
    }

    #[test]
    fn a_clear_no_leaves_no_doubt_and_an_older_doubt_stays() {
        let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
        acts.write(&asks, "yes");
        for (code, stderr) in [(3, "REFUSED"), (2, "invalid choice: 'answer'")] {
            acts.begin(&asks, Act::Answer, t).unwrap();
            acts.end(ended(code, stderr), 1, t);
            acts.seen(2);
            assert_eq!(acts.draft(377).unwrap().unsure, None);
        }
        assert!(acts.said(377, t).unwrap().text.contains("too old"));
        acts.begin(&asks, Act::Answer, t).unwrap();
        acts.end(killed(), 1, t);
        acts.seen(2);
        acts.begin(&asks, Act::Answer, t).unwrap();
        acts.end(ended(3, "REFUSED: L377 is running"), 1, t);
        assert!(acts.draft(377).unwrap().unsure.is_some());
    }

    #[test]
    fn a_window_that_was_closed_during_a_send_does_not_know_and_finds_out() {
        let (mut acts, asks, t) = (Acts::default(), work(377), Instant::now());
        acts.notes(377, &[], t);
        acts.write(&asks, "yes");
        acts.begin(&asks, Act::Answer, t).unwrap();
        let text = serde_json::to_string(acts.drafts()).unwrap();
        let mut acts = Acts::new(serde_json::from_str(&text).unwrap());
        assert!(acts.draft(377).unwrap().unsure.is_some());
        assert!(acts.notes(377, &["yes".into()], t));
        assert_eq!(acts.draft(377), None);
    }

    #[test]
    fn choosing_cancel_twice_only_asks() {
        let (mut acts, runs, t) = (Acts::default(), work(388), Instant::now());
        for s in 0..5 {
            let later = t + Duration::from_secs(s);
            assert_eq!(acts.choose(&runs, Act::Cancel, later), None);
            assert!(acts.asks_to_cancel(388) && acts.running.is_none());
        }
        assert!(acts.yes_cancel(&runs, t + Duration::from_secs(5)).is_some());
    }

    #[test]
    fn a_draft_goes_with_its_work() {
        let (mut acts, day) = (Acts::default(), wire::day(DAY).unwrap());
        for id in [377, 380, 369] {
            acts.write(&work(id), "x");
        }
        assert!(acts.forget_ended(&day.works), "L369 is done");
        let open: Vec<Work> = day.works.into_iter().filter(|w| w.id != 380).collect();
        assert!(acts.forget_ended(&open), "L380 ended on another day");
        assert_eq!(acts.drafts().keys().copied().collect::<Vec<_>>(), [377]);
        assert!(!acts.forget_ended(&open));
    }
}
