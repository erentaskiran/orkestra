//! In which state the window is, and what a key does in it.
use super::super::keys::does;
use super::super::look::REPLAY;
use super::*;

/// Seconds in which Enter still belongs to the time that was typed.
const ENDS_A_TIME: f64 = 1.;

impl Hand {
    pub fn mode(&self, world: &World) -> Mode {
        if self.film.is_some() {
            return Mode::ComingBack;
        }
        if self.sheet {
            return Mode::Sheet;
        }
        match self.field {
            Some(Field::New { .. }) => return Mode::TypesNew,
            Some(Field::Line(_)) => return Mode::TypesLine,
            Some(Field::Words(_)) => return Mode::TypesWords,
            Some(Field::Find { .. }) => return Mode::TypesFind,
            Some(Field::Time { .. }) => return Mode::TypesTime,
            None => {}
        }
        if self.view == View::Page {
            return match self.page {
                Page::First => Mode::First,
                Page::Runs => Mode::FirstRuns,
                Page::Ready => Mode::FirstReady,
                Page::Opened => Mode::Itself,
            };
        }
        if self.brake.is_some() {
            return Mode::Brake;
        }
        if let Some(trouble) = self.trouble_here() {
            match (trouble.sort.lets_work(), self.pick(world)) {
                (false, None) => return Mode::Trouble,
                (false, Some(_)) => return Mode::TroubleChosen,
                (true, None) => return Mode::TroubleBeside,
                (true, Some(_)) => {}
            }
        }
        if let View::Change(id) = self.view {
            let stops = world.work(id).is_some_and(|w| self.can_stop(w, world));
            return if stops {
                Mode::Change
            } else {
                Mode::ChangeStill
            };
        }
        let page = self.page(world);
        if page.is_some_and(|w| w.merged(self.at)) {
            return if self.lifted {
                Mode::PieceOut
            } else {
                Mode::Merged
            };
        }
        let failed = page.filter(|w| self.failed(w));
        if let Some(work) = failed {
            return match self.ready_way(work.id).is_some() {
                true => Mode::EndedReady,
                false => Mode::Ended,
            };
        }
        let page = page.is_some();
        if !self.follows && !matches!(self.view, View::Day | View::Weeks) {
            return if page { Mode::PastPage } else { Mode::Past };
        }
        if let Some(ask) = self.asked(world) {
            return match (page, self.acts.ready(On::Ask(ask.id)).is_some()) {
                (false, false) => Mode::Question,
                (false, true) => Mode::QuestionReady,
                (true, false) => Mode::QuestionPage,
                (true, true) => Mode::QuestionPageReady,
            };
        }
        if let Some(id) = self.queued_at_hand(world) {
            return match self.goes_out(id) {
                false => Mode::Queued,
                true => Mode::QueuedReady,
            };
        }
        if let Some((work, act)) = self.silent_at_hand(world) {
            return match (page, self.ends(work.id, act)) {
                (false, false) => Mode::Silent,
                (false, true) => Mode::SilentReady,
                (true, false) => Mode::SilentPage,
                (true, true) => Mode::SilentPageReady,
            };
        }
        if self.failed_in_day(world).is_some() {
            return Mode::DayEnded;
        }
        match self.view {
            View::One(_) => Mode::Work,
            View::Day => Mode::Day,
            View::Weeks => Mode::Weeks,
            _ => Mode::Rows,
        }
    }

    pub fn press(&mut self, key: Key, world: &World) -> Vec<Effect> {
        // Pressed twice by accident, it would go into the next thing. After the last digit of a time
        // many press it to end the field, which has closed by itself.
        let again = world.clock - self.committed < TWICE;
        let ends_a_time = world.clock - self.arrived < ENDS_A_TIME;
        if key == Key::Enter && (again || ends_a_time) && self.field.is_none() {
            self.arrived = f64::NEG_INFINITY;
            return Vec::new();
        }
        let mode = self.mode(world);
        let paper = !matches!(mode, Mode::TroubleChosen) && self.field.is_none();
        if key == Key::Enter && paper && self.unread(world.clock).is_some() {
            return Vec::new();
        }
        let what = does(mode, key);
        let mut effects = Vec::new();
        if !matches!(what, Do::Nothing(_) | Do::Letter) {
            self.said = None;
            self.arrived = f64::NEG_INFINITY;
        }
        self.act(what, key, world, &mut effects);
        if !matches!(what, Do::Commit | Do::Repair | Do::FieldEnter) {
            self.see_paper(true, world);
        }
        effects
    }

    /// A click ends the film too. Whether it also does what lies under it.
    pub fn end_film(&mut self, right_of_line: bool) -> bool {
        self.film.take().is_none() || right_of_line
    }

    pub(super) fn act(&mut self, what: Do, key: Key, world: &World, effects: &mut Vec<Effect>) {
        match what {
            Do::Nothing(_) => {}
            Do::New => self.begin_new(world, effects),
            Do::ProjectUp => self.project_by(-1, world, effects),
            Do::ProjectDown => self.project_by(1, world, effects),
            Do::OutOfQueue => self.prepare_out(world),
            Do::PutAway => self.put_away(world),
            Do::PartUp | Do::PartDown | Do::PartEnter | Do::PartOut => {
                effects.push(Effect::Part(what));
            }
            Do::FilmOut => self.film = None,
            Do::FilmAct => {
                self.film = None;
                let mode = self.mode(world);
                self.act(does(mode, key), key, world, effects);
            }
            Do::Letter => {
                let letter = key.sign().chars().next().filter(|_| key.sign().len() == 1);
                if self.mode_of_time() {
                    self.letter(letter.unwrap_or(' '), world);
                }
            }
            Do::Undo => self.undo(world, effects),
            Do::Enter => self.enter(world),
            Do::Out => self.out(),
            Do::Now => {
                self.view = View::All;
                self.now(world);
            }
            Do::Up => self.move_by(-1, world, effects),
            Do::Down => self.move_by(1, world, effects),
            Do::LinesUp => self.lines(-1, world, effects),
            Do::LinesDown => self.lines(1, world, effects),
            Do::Page => self.scroll_change(world.page.saturating_sub(2) as isize, world),
            Do::NextFile => self.next_file(world),
            Do::Yes => self.yes(world),
            Do::No => self.no(world),
            Do::Choose => match (key, self.asked(world)) {
                (Key::Digit(digit), Some(_)) => self.choose_answer(digit, world),
                _ => self.choose(key, world),
            },
            Do::Unready => self.unready(world),
            Do::Commit => self.commit(world),
            Do::Words => self.begin_words(world, effects),
            Do::WayUp => self.way_by(-1, world),
            Do::WayDown => self.way_by(1, world),
            Do::Lift => match self.page(world).is_some_and(|w| !w.pieces.is_empty()) {
                true => self.lifted = true,
                false => self.say(
                    world,
                    "ork has not tried yet what happens without each piece.",
                ),
            },
            Do::PutBack => self.lifted = false,
            Do::PieceUp => self.piece_by(-1, world, effects),
            Do::PieceDown => self.piece_by(1, world, effects),
            Do::Brake => {
                self.leave_change();
                self.brake = Some(Brake::open(None, &self.holds));
            }
            Do::BrakeOne => self.brake_one(world),
            Do::Weaker | Do::Stronger => {
                if let Some(brake) = &mut self.brake {
                    let by = if what == Do::Stronger { 1 } else { -1 };
                    brake.pull(by, &self.holds, world.can);
                }
            }
            Do::Notch => {
                if let (Some(brake), Key::Digit(digit)) = (&mut self.brake, key)
                    && let Some(notch) = brake.steps(&self.holds, world.can).get(digit - 1)
                {
                    brake.notch = *notch;
                }
            }
            Do::BrakeNow => self.brake_now(world, effects),
            Do::BrakeLeave => self.brake = None,
            Do::Find => {
                self.brake = None;
                self.field = Some(Field::Find {
                    text: String::new(),
                    place: 0,
                    found: Found::default(),
                });
                effects.push(Effect::Write(String::new()));
            }
            Do::Time => {
                self.brake = None;
                self.field = Some(Field::Time {
                    digits: String::new(),
                    back: 0,
                    wrong: None,
                });
            }
            // With a question under the hand the day has its keys, and d still leads on.
            Do::Day if self.view != View::Day => {
                self.brake = None;
                self.now(world);
                self.view = View::Day;
                self.chosen = None;
            }
            Do::Day | Do::Weeks => {
                self.view = View::Weeks;
                self.day_back = 0;
            }
            Do::Before | Do::After => self.next_event(what == Do::After, world),
            Do::Play => self.speed = if self.speed > 0. { 0. } else { REPLAY },
            Do::Repair => {
                let sort = self.trouble.as_ref().map(|t| t.sort);
                match sort.and_then(|sort| Some((sort, sort.repair()?.1))) {
                    Some((sort, then)) => {
                        self.trouble = self.second.take();
                        self.committed = world.clock;
                        self.say(world, then);
                        effects.push(Effect::Repair(sort));
                    }
                    None => self.say(
                        world,
                        "ork has no command for this. The paper says what helps.",
                    ),
                }
            }
            Do::Sheet => self.sheet = true,
            Do::SheetOut => self.sheet = false,
            Do::FieldOut => {
                self.leave_new(world);
                if self.view == View::Page && self.page == Page::Ready {
                    self.say(world, "n opens it again.");
                }
            }
            Do::FieldEnter => self.field_enter(world, effects),
            Do::FoundUp => self.found_by(-1),
            Do::FoundDown => self.found_by(1),
            Do::DayBefore => self.day_by(1),
            Do::DayAfter => self.day_by(-1),
        }
    }
}
