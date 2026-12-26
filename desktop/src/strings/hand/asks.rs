//! Questions: which stands open, what he prepares and writes for it, and what comes of an answer.
use super::super::ask::{Ask, AskId, Told};
use super::super::look::STEPS_OF_MONEY;
use super::*;

/// An answer that was given here. It is shown at once and sent when nobody takes it back.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Given<'a> {
    pub give: &'a Give,
    /// On the clock of the window.
    pub at: f64,
    pub sent: bool,
}

/// An answer that ork does not have.
#[derive(Clone, PartialEq, Debug)]
pub struct Lost {
    pub why: String,
    /// It never reached ork, so the same answer stands ready to go out again.
    pub again: bool,
}

impl Hand {
    /// The questions at the time on the line, the oldest first.
    pub fn asks<'a>(&self, world: &World<'a>) -> Vec<&'a Ask> {
        let all = world.model.works.iter().flat_map(|w| &w.facts.asks);
        let given = |ask: &Ask| self.follows && self.acts.done(On::Ask(ask.id)).is_some();
        let ended = |ask: &Ask| self.holds.ended(ask.id.work, self.at);
        let mut asks: Vec<&Ask> = all
            .filter(|a| a.from <= self.at && self.at < a.until && !given(a) && !ended(a))
            .collect();
        asks.sort_by(|a, b| a.from.total_cmp(&b.from));
        asks
    }

    pub fn open_ask<'a>(&self, world: &World<'a>) -> Option<&'a Ask> {
        let mut asks = self.asks(world);
        if let View::One(id) | View::Change(id) = self.view {
            asks.retain(|a| a.id.work == id);
        }
        let open = asks.iter().position(|a| Some(a.id) == self.open);
        asks.get(open.unwrap_or(0)).copied()
    }

    /// The question that the keys answer now.
    pub fn asked<'a>(&self, world: &World<'a>) -> Option<&'a Ask> {
        if !self.follows {
            return None;
        }
        match self.view {
            View::One(_) => self.open_ask(world),
            View::Change(_) | View::Weeks | View::Page => None,
            View::All | View::Day => match self.pick(world)? {
                Pick::Ask(id) => self.asks(world).into_iter().find(|a| a.id == id),
                Pick::Work(_) => None,
            },
        }
    }

    pub fn ready(&self, ask: AskId) -> Option<Ready> {
        match self.acts.ready(On::Ask(ask))? {
            What::Answer(Give::Ready(ready)) => Some(*ready),
            What::Answer(Give::Picks(_, Some(_))) => Some(Ready::Yes),
            _ => None,
        }
    }

    /// The answers that he has chosen so far, one for each question of the stop from the first on.
    pub fn picks(&self, ask: AskId) -> &[usize] {
        match self.acts.ready(On::Ask(ask)) {
            Some(What::Answer(Give::Picks(picks, _))) => picks,
            _ => &[],
        }
    }

    pub(super) fn choose_answer(&mut self, digit: usize, world: &World) {
        let Some(ask) = self.asked(world) else {
            return;
        };
        let decisions = &ask.told.choices;
        if decisions.is_empty() {
            return self.say(world, "This question has no numbered answers.");
        }
        let mut picks = self.picks(ask.id).to_vec();
        // The last one is chosen anew, until Enter.
        picks.truncate(decisions.len() - 1);
        let many = decisions[picks.len()].choice.answers.len();
        if digit > many {
            return self.say(world, format!("There are only {many} answers."));
        }
        picks.push(digit - 1);
        let words = ask.told.decided(&picks);
        self.lost.remove(&ask.id);
        let what = What::Answer(Give::Picks(picks, words));
        self.acts.prepare(On::Ask(ask.id), what);
    }

    /// What he has written for this question, or for an earlier one of the same work that is over.
    pub fn words(&self, ask: AskId) -> &str {
        let mine = self.words.get(&ask).or_else(|| {
            let first = AskId { number: 0, ..ask };
            let earlier = self.words.range(first..ask).rev();
            earlier.map(|(_, words)| words).find(|w| !w.is_empty())
        });
        mine.map_or("", String::as_str)
    }

    /// An answer that was just given, while its paper closes.
    pub fn given(&self, ask: AskId) -> Option<Given<'_>> {
        let done = self.acts.done(On::Ask(ask))?;
        let What::Answer(give) = &done.what else {
            return None;
        };
        let (at, sent) = (done.at, done.step > Step::Held);
        Some(Given { give, at, sent })
    }

    /// The last answer to this question did not get to ork.
    pub fn lost(&self, ask: AskId) -> Option<&Lost> {
        self.lost.get(&ask)
    }

    /// A question that is over takes with it what was prepared for it. What he wrote stays.
    pub(super) fn leave_what_is_over(&mut self, world: &World) {
        let open = |id: AskId| {
            let work = world.work(id.work);
            let mut asks = work.into_iter().flat_map(|w| &w.facts.asks);
            asks.any(|a| a.id == id && world.end < a.until)
        };
        let prepared: Vec<On> = self.acts.all_ready().collect();
        for on in prepared {
            if matches!(on, On::Ask(id) if !open(id)) {
                self.acts.unprepare(on);
            }
        }
        self.lost.retain(|id, _| open(*id));
        self.acts.forget(|on, done| match on {
            On::Ask(id) => done.step == Step::Taken && !open(id),
            _ => false,
        });
        if let Some(Field::Words(id)) = self.field
            && !self.asks(world).iter().any(|a| a.id == id)
        {
            self.field = None;
            let words = format!(
                "L{} does not ask this any more. Your words are kept.",
                id.work
            );
            self.say(world, words);
        }
    }

    pub(super) fn yes(&mut self, world: &World) {
        if self.failed_page(world).is_some() {
            return self.way_by(1, world);
        }
        if let Some((work, act)) = self.silent_at_hand(world) {
            return self.prepare_the_end_of(work.id, act);
        }
        let Some(ask) = self.asked(world) else {
            return;
        };
        let next = self
            .picks(ask.id)
            .len()
            .min(ask.told.choices.len().max(1) - 1);
        if let Some(decision) = ask.told.choices.get(next) {
            return match decision.choice.advised {
                Some(advised) => self.choose_answer(advised + 1, world),
                None => self.say(world, "Choose one of the answers with its number."),
            };
        }
        let ready = match (&ask.told, self.ready(ask.id)) {
            (Told { money: Some(_), .. }, Some(Ready::Steps(n))) => {
                Ready::Steps((n + 1).min(STEPS_OF_MONEY))
            }
            (Told { money: Some(_), .. }, _) => Ready::Steps(1),
            (Told { file: Some(_), .. }, _) => Ready::Yes,
            (told, _) if told.can_go_on() => Ready::Yes,
            // Only words can answer it.
            _ => return self.say(world, "Only your own words can answer this. Press w."),
        };
        self.prepare(ask.id, ready, world);
    }

    fn prepare(&mut self, ask: AskId, ready: Ready, world: &World) {
        self.lost.remove(&ask);
        let what = What::Answer(Give::Ready(ready));
        if self.acts.prepare(On::Ask(ask), what) {
            self.say(world, "It is prepared. Enter does it.");
        }
    }

    pub(super) fn no(&mut self, world: &World) {
        if let Some(ask) = self.asked(world) {
            self.prepare(ask.id, Ready::No, world);
        }
    }

    pub(super) fn begin_words(&mut self, world: &World, effects: &mut Vec<Effect>) {
        if let Some(ask) = self.asked(world) {
            self.field = Some(Field::Words(ask.id));
            effects.push(Effect::Write(self.words(ask.id).to_owned()));
        }
    }

    pub(super) fn give(&mut self, ask: &Ask, give: Give, world: &World) {
        let name = format!("L{}", ask.id.work);
        let what = match &give {
            Give::Words(_) => format!("your words to {name}"),
            Give::Ready(Ready::No) => format!("the no to {name}"),
            Give::Ready(_) if ask.told.file.as_ref().is_some_and(|f| f.rows.is_empty()) => {
                format!("the file for {name}")
            }
            Give::Ready(_) if ask.told.file.is_some() => format!("the line for {name}"),
            Give::Ready(Ready::Steps(_)) => format!("the money for {name}"),
            _ => format!("the answer to {name}"),
        };
        if let Give::Words(_) = give {
            let first = AskId {
                number: 0,
                ..ask.id
            };
            self.words.retain(|id, _| *id < first || *id > ask.id);
        }
        self.lost.remove(&ask.id);
        self.open = None;
        if matches!(self.view, View::All | View::Day) {
            self.chosen = None;
        }
        self.do_it(On::Ask(ask.id), What::Answer(give), what, world);
    }

    /// His answer is taken back, and stands as it was.
    pub(super) fn take_back_answer(&mut self, ask: AskId, give: Give) {
        match give {
            Give::Ready(_) | Give::Picks(..) => {
                self.acts.prepare(On::Ask(ask), What::Answer(give));
            }
            Give::Words(words) => _ = self.words.insert(ask, words),
        }
        self.open = Some(ask);
        if self.view != View::One(ask.work) {
            self.view = View::All;
            self.chosen = Some(Pick::Ask(ask));
        }
    }

    /// ork does not have his answer: the question stands again and says so. Only what never got there
    /// can go out again with one key; after all else he should look first.
    pub(super) fn lose_answer(&mut self, ask: AskId, give: Give, why: &str, again: bool) {
        if let Some(words) = give.words() {
            self.words.insert(ask, words.to_owned());
        }
        if again {
            self.acts.prepare(On::Ask(ask), What::Answer(give));
        }
        let why = why.to_owned();
        self.lost.insert(ask, Lost { why, again });
        // He has not read this yet, so an Enter for something else must not send it.
        self.paper = None;
    }

    /// What he has written for a question and ork has not taken yet.
    pub fn unsent_words(&self) -> BTreeMap<AskId, String> {
        let mut all = self.words.clone();
        for (on, done) in self.acts.all_done() {
            if let (On::Ask(ask), What::Answer(give)) = (on, &done.what)
                && let Some(words) = give.words().filter(|_| done.step < Step::Taken)
            {
                all.insert(ask, words.to_owned());
            }
        }
        all.retain(|_, text| !text.trim().is_empty());
        all
    }
}
