//! Moves everything on by one frame: where each work, paper and scale wants to be, and how far it is.
use std::collections::BTreeSet;

use super::super::ask::Ask;
use super::super::brake::Notch;
use super::super::hand::{Give, Ready};
use super::super::notes;
use super::super::places::Stay;
use super::super::question::Question;
use super::super::space::{Guest, Paper, Plan, Pose, Room, Spot, View, plan};
use super::super::trouble::Trouble;
use super::*;

impl Strings {
    pub(super) fn guests(&self) -> Vec<Guest> {
        let at = self.hand.at;
        let asks: Vec<u32> = self.asks().iter().map(|a| a.id.work).collect();
        let page = match self.hand.view {
            View::One(id) | View::Change(id) => Some(id),
            _ => None,
        };
        let here = self.model.works.iter().filter(|w| {
            let remembered = |end: Time| end > at - DAY;
            let merged = w.merged(at) && w.facts.ended.is_some_and(remembered);
            let row = self.rows.works().contains(&w.id) || self.hand.is_queued(w.id, &self.model);
            row || merged || page == Some(w.id) || asks.contains(&w.id)
        });
        let guest = |w: &Work| {
            let merged = w.merged(at);
            let ended = w.facts.ended.unwrap_or(at);
            Guest {
                id: w.id,
                asks: asks.contains(&w.id),
                queued: self.hand.is_queued(w.id, &self.model),
                merged,
                failed: self.hand.failed(w),
                lines: self.lines_of(w),
                ended: self
                    .river
                    .landing(w.id)
                    .or(self.axis.map(|axis| axis.x(self.fold.drawn(ended))))
                    .unwrap_or(0.),
            }
        };
        let mut guests: Vec<Guest> = here.map(guest).collect();
        // What was merged first lies furthest from the line.
        let time = |g: &Guest| {
            let work = self.model.find(g.id);
            let time = work.and_then(|w| match g.merged {
                true => w.facts.ended,
                false => w.start(),
            });
            time.unwrap_or(0.)
        };
        guests.sort_by(|a, b| time(a).total_cmp(&time(b)));
        guests
    }

    /// How many lines of its own stand in it now. A merged one keeps them until ork tells more of it.
    fn lines_of(&self, work: &Work) -> usize {
        let at = self.hand.at;
        let count = || {
            let lines = work.code(at).lines;
            lines.iter().filter(|id| work.own(**id)).count()
        };
        if !work.merged(at) {
            return count();
        }
        let mut merged = self.lines_of_merged.borrow_mut();
        let known = merged.entry(work.id).or_insert((work.edition, 0));
        if known.1 == 0 || known.0 != work.edition {
            *known = (work.edition, count());
        }
        known.1
    }

    /// Gives the works that run a place, and keeps the row of one that is over until another needs it.
    fn settle_rows(&mut self) {
        if self.jumped {
            self.rows.forget();
        }
        let holds = &self.hand.holds;
        let works = self.model.works.iter().filter(|w| !holds.keeps_out(w));
        let stay = |w: &Work| {
            Some(Stay {
                work: w.id,
                start: w.start()?,
                end: w
                    .facts
                    .ended
                    .unwrap_or(NEVER)
                    .min(holds.ended_at(w.id).unwrap_or(NEVER)),
            })
        };
        let mut works: Vec<Stay> = works.filter_map(stay).collect();
        works.sort_by(|a, b| f64::total_cmp(&a.start, &b.start));
        let (pick, bands) = (self.pick, &self.bands);
        let places = self.model.past.places;
        self.rows.settle(&works, self.hand.at, places, |id| {
            let flies = bands
                .get(&id)
                .is_some_and(|b| b.merged.is_some() && !b.has_landed());
            !flies && pick != Some(Pick::Work(id))
        });
    }

    /// Those that wait for their start, in their order, and the new ones after them.
    pub(super) fn queue(&self) -> Vec<u32> {
        let works = self.model.works.iter();
        let mut works: Vec<&Work> = works
            .filter(|w| self.hand.is_queued(w.id, &self.model))
            .collect();
        works.sort_by_key(|w| (w.facts.queued, w.id));
        works.into_iter().map(|w| w.id).collect()
    }

    /// Shows what was given to ork here as a row, until ork has numbered it.
    fn show_new_works(&mut self) {
        let is_new = |id: u32| self.hand.new_works().any(|new| new.id == id);
        let gone = |w: &&Work| w.id >= FIRST_NEW && !is_new(w.id);
        let gone: Vec<u32> = self.model.works.iter().filter(gone).map(|w| w.id).collect();
        gone.into_iter().for_each(|id| self.model.forget(id));
        for new in self.hand.new_works() {
            self.model.work(new.id).tell(new.facts());
        }
    }

    /// The questions of this moment, also for a frame in which the machine is not asked.
    fn asks(&self) -> Vec<&Ask> {
        self.hand.asks(&World {
            model: &self.model,
            end: self.end(),
            clock: self.clock(),
            rows: &[],
            page: self.page,
            can: self.can,
            projects: &self.projects,
        })
    }

    fn open_ask(&self) -> Option<AskId> {
        let world = World {
            model: &self.model,
            end: self.end(),
            clock: self.clock(),
            rows: &[],
            page: self.page,
            can: self.can,
            projects: &self.projects,
        };
        self.hand.open_ask(&world).map(|a| a.id)
    }

    /// How far a work has come: one that asks, is stopped or has ended stands still there.
    pub(super) fn reached(&self, work: &Work) -> Time {
        let at = self.hand.at;
        let asked = match work.facts.asks.is_empty() {
            true => None,
            false => {
                let asks = self.asks().into_iter().filter(|a| a.id.work == work.id);
                asks.map(|a| a.from).min_by(Time::total_cmp)
            }
        };
        let stopped = self.hand.holds.stands_at(work, at);
        let trouble = self.hand.all_stand().map(|t| t.from);
        [asked, stopped, trouble, work.facts.ended]
            .into_iter()
            .flatten()
            .fold(at, Time::min)
    }

    /// The time that stands on the line.
    pub(super) fn on_line(&self) -> Time {
        match self.hand.view {
            View::One(id) | View::Change(id) => {
                let work = self.model.find(id);
                let over = work.filter(|w| w.merged(self.hand.at) || self.hand.failed(w));
                over.map_or(self.hand.at, |w| self.reached(w))
            }
            _ => self.hand.at,
        }
    }

    /// Lines that the user has let in stand in the code at once, and go when he takes them back.
    fn let_in(&mut self) {
        let given: Vec<(AskId, String, String)> = self
            .model
            .works
            .iter()
            .flat_map(|w| &w.facts.asks)
            .filter_map(|ask| {
                let given = self.hand.given(ask.id)?;
                let yes = matches!(given.give, Give::Ready(Ready::Yes));
                let file = ask.told.file.as_ref().filter(|_| yes)?;
                let line = file.rows.iter().find(|r| r.0 == '+')?;
                Some((ask.id, file.path.clone(), line.1.clone()))
            })
            .collect();
        let gone: Vec<AskId> = self.lent.keys().copied().collect();
        for id in gone {
            if !given.iter().any(|g| g.0 == id)
                && let Some(line) = self.lent.remove(&id)
            {
                self.model.work(id.work).take_out(line);
            }
        }
        for (id, path, text) in given {
            if !self.lent.contains_key(&id) {
                let line = self.model.work(id.work).let_in(&path, &text, self.hand.at);
                self.lent.insert(id, line);
            }
        }
    }

    /// Moves everything on. None for no motion: all is where it wants to be.
    pub(super) fn step(&mut self, seconds: Option<f32>, now: f64) -> Plan {
        if self.hand.speed > 0. {
            let speed = self.hand.speed;
            let at = self.hand.at + f64::from(seconds.unwrap_or(0.033)) * speed;
            self.with_hand(|hand, world| {
                hand.go_to(at, world);
                hand.speed = if hand.follows { 0. } else { speed };
            });
        }
        self.with_hand(|hand, world| hand.settle(world));
        self.let_in();
        self.show_new_works();

        self.settle_rows();
        let guests = self.guests();
        let new_work =
            self.hand.view == View::All && matches!(self.hand.field, Some(Field::New { .. }));
        // While he writes new work, the questions stay closed below it.
        let open = self.open_ask().filter(|_| !new_work);
        let stops = |t: &Trouble| !t.sort.lets_work();
        let hidden = self.hand.trouble_here().is_some_and(stops);
        let asks = self.asks().into_iter().filter(|_| !hidden);
        let papers: Vec<Paper> = asks
            .map(|ask| Paper {
                ask: ask.id,
                open: Some(ask.id) == open,
                need: self.questions.get(&ask.id).and_then(|q| q.need),
            })
            .collect();
        let pick = self.with_hand(|hand, world| hand.pick(world));
        let brake = self.hand.brake;
        let mut rows = self.rows.works().to_vec();
        rows.append(&mut self.queue());
        let plan = plan(&Room {
            width: self.size.0,
            height: self.size.1,
            view: self.hand.view,
            guests: &guests,
            rows: &rows,
            places: self.model.past.places,
            papers: &papers,
            chosen: match pick {
                Some(Pick::Work(id)) => Some(id),
                _ => None,
            },
            first: self.first_row,
            finds: matches!(self.hand.field, Some(Field::Find { .. })),
            trouble: self.hand.trouble_here().is_some(),
            new_work: new_work.then(|| {
                let scale = super::super::space::scale(self.size.0, self.size.1);
                new_work::size_and_height(scale, self.lines_of_new).1
            }),
            shut: brake.is_some_and(|b| b.one.is_none() && b.notch == Notch::NoNew),
        });
        self.first_row = plan.first;
        let watched = seconds.is_some() && !self.jumped;
        self.scales(&plan, seconds);
        self.jumped = false;
        self.bands_go(&plan, seconds, now, watched);
        self.first_seen.clear();
        self.questions_go(&plan, seconds);
        plan
    }

    /// How far each picture is while the way back is shown, the oldest work first.
    fn build_the_wall(&mut self, ids: &[u32], now: f64) {
        let Some(film) = self.hand.film else {
            self.bands.values_mut().for_each(|b| b.built = 1.);
            return;
        };
        let ended = |id: &u32| self.model.find(*id).and_then(|w| w.facts.ended);
        let mut wall: Vec<(Time, u32)> = ids
            .iter()
            .filter_map(|id| Some((ended(id)?, *id)))
            .collect();
        wall.retain(|(_, id)| self.bands[id].merges.goal == 1. && self.bands[id].shown.goal == 1.);
        wall.sort_by(|a, b| a.0.total_cmp(&b.0));
        for (place, (_, id)) in wall.iter().enumerate() {
            if let Some(band) = self.bands.get_mut(id) {
                band.built = film.picture(now, place, wall.len());
            }
        }
    }

    fn bands_go(&mut self, plan: &Plan, seconds: Option<f32>, now: f64, watched: bool) {
        for (id, spot) in &plan.spots {
            let band = self.bands.entry(*id).or_insert_with(|| Band::new(*id));
            band.go(*spot, plan.scale);
        }
        let is_row = |spot: &Spot| matches!(spot, Spot::Row { .. });
        let rows = plan.spots.iter().filter(|(_, spot)| is_row(spot));
        let rows: BTreeSet<u32> = rows.map(|(id, _)| *id).collect();
        let here: BTreeSet<u32> = plan.spots.iter().map(|(id, _)| *id).collect();
        for (id, band) in &mut self.bands {
            if !here.contains(id) {
                band.leave();
            } else if !rows.contains(id) {
                band.leave_row();
            }
        }
        self.bands.retain(|_, b| {
            let here = |s: &Spring| s.goal > 0. || s.moves();
            here(&b.shown) || here(&b.stays)
        });
        let ids: Vec<u32> = self.bands.keys().copied().collect();
        self.build_the_wall(&ids, now);
        let runs = self.hand.speed > 0.;
        let tested = |id: &u32| {
            let work = self.model.find(*id);
            runs && work
                .is_some_and(|w| w.is_tested(self.hand.at) && self.reached(w) == self.hand.at)
        };
        let tested: Vec<u32> = ids.iter().copied().filter(tested).collect();
        for id in ids {
            let Some(work) = self.model.find(id) else {
                continue;
            };
            let reached = self.reached(work);
            let behind = self.fold.drawn(self.on_line()) - self.fold.drawn(reached);
            let at = self.hand.at;
            let silent = say::silent(work, reached).map(|(_, act)| act);
            let silent = silent.filter(|act| !self.hand.goes_without(id, act));
            let ends = silent.is_some_and(|act| self.hand.ends(id, act));
            let ready = ends || self.hand.ready_way(id).is_some() || self.hand.goes_out(id);
            let lifted = self.hand.lifted;
            let band = self.bands.get_mut(&id).expect("it is one of the keys");
            band.merged = work.facts.ended.filter(|_| work.merged(at));
            // A picture keeps the strings of its work only until it lies.
            band.behind.goal = if band.merged.is_some() || band.pose == Pose::Over {
                0.
            } else {
                behind.max(0.) as f32
            };
            let red = work.broken(reached).next().is_some();
            band.test(tested.contains(&id), runs && !red, now);
            band.group = match (band.trembles.at > 0., tested.len()) {
                (true, 3..) => GROUP_OF_MANY,
                (true, _) => GROUP_THAT_TREMBLES,
                _ => GROUP,
            };
            band.silent = band.merged.is_none() && silent.is_some();
            band.notes = match band.pose {
                Pose::Alone => work.broken(reached).take(1).map(|l| (l, NOTE)).collect(),
                _ => Vec::new(),
            };
            let bugs = notes::shown(work, &self.hand, band.pose, reached);
            let wide = self.size.0 - self.line.goal;
            band.notes
                .extend(bugs.map(|bug| (bug.line, notes::height(work, bug, wide / plan.scale))));
            for note in &mut band.notes {
                note.1 *= plan.scale;
            }
            band.let_in.goal = f32::from(u8::from(ready));
            let watched = watched && !self.first_seen.contains(&id);
            band.look(work, &self.fold, reached, now, watched);
            if band.pose == Pose::Finished {
                band.lift.goal = f32::from(u8::from(lifted));
                if let Some(piece) = self.hand.piece(work) {
                    let tests = work.lines_of_tests(&piece.fails, reached);
                    band.piece(&piece.lines, &tests);
                }
            }
            let mut lent = self.lent.iter().filter(|(ask, _)| ask.work == id);
            if let Some((_, line)) = lent.next_back() {
                band.show_now(*line);
            }
            if let Some(line) = self.shows.take_if(|(work, _)| *work == id) {
                band.show(Some(line.1));
            }
            band.look(work, &self.fold, reached, now, watched);
            band.step(seconds);
            band.lay(now, plan.scale);
        }
    }

    fn questions_go(&mut self, plan: &Plan, seconds: Option<f32>) {
        for (paper, top, height) in &plan.papers {
            let id = paper.ask;
            if !self.questions.contains_key(&id) {
                let work = self.model.find(id.work);
                let ask = work.and_then(|w| w.facts.asks.iter().find(|a| a.id == id).cloned());
                let title = work.map_or(String::new(), |w| w.facts.title.clone());
                if let Some(ask) = ask {
                    self.questions.insert(id, Question::new(ask, title));
                }
            }
            if let Some(question) = self.questions.get_mut(&id) {
                let most = (plan.paper_most, plan.most_of_words);
                question.go(*top, *height, paper.open, most);
            }
        }
        let resized = self.need_of != self.size;
        self.need_of = self.size;
        for (id, question) in &mut self.questions {
            if resized {
                question.need = None;
            }
            if !plan.papers.iter().any(|p| p.0.ask == *id) {
                let given = self.hand.given(*id).map(|g| g.give);
                let band = self.bands.get(&id.work);
                let onto = self.lent.get(id).zip(band);
                let onto = onto.and_then(|(line, band)| band.place_of(*line));
                question.leave(given, onto);
            }
            let ready = self.hand.ready(*id);
            question.step(seconds, ready);
        }
        self.questions.retain(|_, q| !q.is_gone());
    }

    fn scales(&mut self, plan: &Plan, seconds: Option<f32>) {
        let (depth, bend) = self.sight();
        self.depth.goal = depth.ln() as f32;
        self.bend.goal = bend.ln() as f32;
        self.line.goal = plan.line;
        let one = |yes: bool| f32::from(u8::from(yes));
        let over = |pose: Pose| matches!(pose, Pose::Finished | Pose::Ended);
        let over = plan
            .spots
            .iter()
            .any(|(_, spot)| matches!(spot, Spot::Row { pose, .. } if over(*pose)));
        let view = self.hand.view;
        self.day.goal = one(view == View::Day);
        self.page_in.goal = one(view == View::Page);
        self.weeks.goal = one(view == View::Weeks);
        self.one.goal = one(matches!(view, View::One(_) | View::Change(_)));
        self.change.goal = one(matches!(view, View::Change(_)));
        self.finds.goal = one(matches!(self.hand.field, Some(Field::Find { .. })));
        self.finished.goal = one(over);
        self.top_line.goal = self.hand.top_line as f32;
        self.brakes.goal = match self.hand.brake.map(|b| b.notch) {
            Some(Notch::AfterStep | Notch::Now | Notch::End) => 1.,
            _ => 0.,
        };
        // In its normal run the scale follows the time at once. A jump takes a moment.
        let drawn = self.fold.drawn(self.on_line());
        let step = drawn - self.drawn;
        let runs = self.hand.speed > 0. || self.hand.follows && (0. ..BEATS).contains(&step);
        if !runs {
            self.behind.at += step as f32;
        }
        self.drawn = drawn;
        if self.line.at == 0. {
            for spring in [
                &mut self.line,
                &mut self.depth,
                &mut self.bend,
                &mut self.behind,
            ] {
                spring.jump(spring.goal);
            }
        }
        for (spring, rate) in [
            (&mut self.line, SPRING_LINE),
            (&mut self.depth, SPRING_SCALE),
            (&mut self.bend, SPRING_SCALE),
            (&mut self.behind, SPRING_JUMP),
            (&mut self.day, SPRING_DAY),
            (&mut self.page_in, SPRING_LINE),
            (&mut self.weeks, SPRING_LINE),
            (&mut self.one, SPRING_LINE),
            (&mut self.change, SPRING_LINE),
            (&mut self.finds, SPRING_LINE),
            (&mut self.finished, SPRING_LINE),
            (&mut self.brakes, SPRING_BRAKE),
            (&mut self.top_line, SPRING),
        ] {
            spring.step(seconds, rate);
        }
        if self.behind.at.abs() < ARRIVED {
            self.behind.jump(0.);
        }
    }

    pub(super) fn moves(&mut self, now: f64) -> bool {
        let springs = [
            &self.line,
            &self.depth,
            &self.bend,
            &self.behind,
            &self.day,
            &self.page_in,
            &self.weeks,
            &self.one,
            &self.change,
            &self.finds,
            &self.finished,
            &self.brakes,
            &self.top_line,
        ];
        let springs = springs.iter().any(|s| s.moves());
        let bands = self
            .bands
            .values_mut()
            .fold(false, |any, b| b.moves(now) | any);
        let questions = self.questions.values().any(Question::moves);
        springs || bands || questions || self.hand.speed > 0. || self.hand.film.is_some()
    }

    /// How many seconds the window looks back, and how many of them run evenly.
    pub(super) fn sight(&self) -> (f64, f64) {
        let at = self.hand.at;
        // As long as it is drawn: a time in which nothing worked is folded.
        let length = |w: &Work, to: Time| {
            let start = w.start().unwrap_or(to);
            self.fold.drawn(to) - self.fold.drawn(start)
        };
        let age = |w: &Work| length(w, at);
        let finds = matches!(self.hand.field, Some(Field::Find { .. }));
        let (depth, bend) = match self.hand.view {
            _ if finds => return (DEPTH_OF_FIND, BEND_OF_FIND),
            View::One(id) | View::Change(id) => match self.model.find(id) {
                Some(work) if work.merged(at) || self.hand.failed(work) => {
                    let length = length(work, self.reached(work));
                    (length * DEPTH_OF_FINISHED, STRAIGHT)
                }
                Some(work) => {
                    let change = matches!(self.hand.view, View::Change(_));
                    let bend = if change { STRAIGHT } else { BEND_OF_ONE };
                    (age(work) * DEPTH_OF_ONE, bend)
                }
                None => (DEPTH_LEAST, BEND),
            },
            _ => {
                let runs = self.model.works.iter().any(|w| w.runs(at));
                let rows = self.rows.works();
                let seen = |w: &&Work| w.runs(at) || !runs && rows.contains(&w.id);
                let seen = self.model.works.iter().filter(seen);
                let oldest = seen.map(age).fold(DEPTH_LEAST, f64::max);
                (oldest.min(DEPTH_MOST) * DEPTH, BEND)
            }
        };
        let depth = self.zoomed.unwrap_or(depth).max(NEAREST);
        (depth, depth * bend)
    }
}
