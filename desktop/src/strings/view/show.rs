//! Draws one frame of the window from where everything is now.
use std::time::Duration;

use gpui_kit::{App, Context, Window, WindowAppearance};

use super::super::brake::{Notch, step_start};
use super::super::caps::CapInks;
use super::super::day::{self, Day};
use super::super::frame::Beside;
use super::super::hand::Page as Stands;
use super::super::keys::{Do, does};
use super::super::line::Turn;
use super::super::paint::Answered;
use super::super::question::Now;
use super::super::river::Scene;
use super::super::say::{Count, Tooth};
use super::super::space::{Plan, Pose, View};
use super::super::{change, change_page, find_page, row, trouble, weeks};
use super::*;
use crate::model::Kind;

/// How many lines the field needs for these words, as many as it can get.
fn lines_of(window: &Window, words: &str, kind: Type, room: f32) -> usize {
    let lines = words.split('\n');
    let lines = lines.map(|l| wrap(window, l, kind, room, LINES_OF_FIELD).len().max(1));
    lines.sum::<usize>().clamp(1, LINES_OF_FIELD)
}

/// One frame, before it is drawn.
pub(super) struct Frame {
    plan: Plan,
    now: f64,
    slow: bool,
    /// Something moves, so another one follows.
    again: bool,
}

impl Strings {
    /// Moves everything on to this frame, before anything of it is drawn.
    pub(super) fn advance(&mut self, window: &mut Window, cx: &mut Context<Self>) -> Frame {
        let room = bar::room(window);
        let size = (f32::from(room.size.width), f32::from(room.size.height));
        self.corner = (f32::from(room.origin.x), f32::from(room.origin.y));
        let resized = self.size != size;
        self.size = size;
        let now = self.clock();
        let slow = window.gpu_specs().is_some_and(|g| g.is_software_emulated);
        let still = cx.reduce_motion() || slow || resized;
        let since = (now - self.last_frame).clamp(0.001, 0.05) as f32;
        self.last_frame = now;
        self.wants_frame = None;
        let watched = !still && !self.jumped;
        let seconds = (!still).then_some(since);
        let plan = self.step(seconds, now);
        let axis = Axis::new(
            self.line.at,
            MARGIN * plan.scale,
            self.drawn - f64::from(self.behind.at),
            self.depth.at.exp(),
            self.bend.at.exp(),
        );
        let turned = self.axis.replace(axis) != Some(axis);
        let shown = 1.
            - self
                .day
                .at
                .max(self.weeks.at)
                .max(self.finds.at)
                .max(self.page_in.at);
        let scene = Scene {
            model: &self.model,
            fold: &self.fold,
            bands: &self.bands,
            rows: &self.rows,
            axis: axis.in_steps(),
            look: Look::of(self.is_dark(window)),
            scale: plan.scale,
            bottom: plan.bottom,
            at: self.hand.at,
            now,
            seconds,
            corner: self.corner,
            watched,
            rows_shown: shown * (1. - self.one.at),
            one: self.one.at,
        };
        self.river.flow(&scene, cx);
        let glides = self.moves(now) || self.river.moves(now);
        // What lies under the scale of time takes its place from the scale of the frame before.
        let again = glides || still && turned;
        Frame {
            plan,
            now,
            slow,
            again,
        }
    }

    pub(super) fn paint(&mut self, frame: &Frame, window: &mut Window, cx: &mut Context<Self>) {
        let has_learnt = self.draw(&frame.plan, frame.slow, frame.now, window, cx);
        if frame.again || has_learnt {
            self.draw_again(frame.slow, window, cx);
        } else {
            self.wake(cx);
        }
    }

    fn draw_again(&mut self, slow: bool, window: &mut Window, cx: &mut Context<Self>) {
        let this = cx.entity().downgrade();
        let again = move |cx: &mut App| {
            this.update(cx, |this, cx| {
                this.waits = false;
                cx.notify();
            })
            .ok();
        };
        if !slow {
            return window.on_next_frame(move |_, cx| again(cx));
        }
        if !std::mem::replace(&mut self.waits, true) {
            cx.spawn(async move |_, cx| {
                cx.background_executor().timer(SLOW_FRAME).await;
                cx.update(again);
            })
            .detach();
        }
    }

    /// At rest nothing is drawn, but the seconds of an answer go on.
    fn wake(&mut self, cx: &mut Context<Self>) {
        let Some(seconds) = self.hand.next_change(self.clock()) else {
            return;
        };
        if std::mem::replace(&mut self.sleeps, true) {
            return;
        }
        cx.spawn(async move |this, cx| {
            let time = Duration::from_secs_f64(seconds + 0.01);
            cx.background_executor().timer(time).await;
            this.update(cx, |this, cx| {
                this.sleeps = false;
                cx.notify();
            })
            .ok();
        })
        .detach();
    }

    pub(super) fn system_is_dark(&self, window: &Window) -> bool {
        matches!(
            window.appearance(),
            WindowAppearance::Dark | WindowAppearance::VibrantDark
        )
    }

    pub(super) fn is_dark(&self, window: &Window) -> bool {
        self.dark.unwrap_or(self.system_is_dark(window))
    }

    /// True when it has found out about a size that the next frame needs: a `notify` while the window
    /// is painted brings no frame.
    fn draw(
        &mut self,
        plan: &Plan,
        slow: bool,
        now: f64,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> bool {
        let look = Look::of(self.is_dark(window));
        let width = self.size.0;
        let k = plan.scale;
        let Some(axis) = self.axis else {
            return false;
        };
        let glides = !slow && self.moves(now);
        let Some(mut tools) = self.tools.take() else {
            return false;
        };
        tools.places.clear();
        let mut turns: Vec<Turn> = Vec::new();
        let mut questions = std::mem::take(&mut self.questions);
        let mut pen = Pen {
            window,
            cx,
            corner: self.corner,
            masks: &mut tools.masks,
            places: &mut tools.places,
            turns: &mut turns,
            look,
            scale: k,
            glides,
        };
        let titles = self.titles(&pen);
        let all = self.bands.values().filter_map(|band| {
            let work = self.model.find(band.id)?;
            let moment = self.moment(band, work, axis, now, slow);
            Some((band, work, Moment { titles, ..moment }))
        });
        let all: Vec<(&Band, &Work, Moment)> = all.collect();
        let mut heads: Vec<(u32, f32)> = Vec::new();
        let covers = [&self.change, &self.finds, &self.page_in];
        let words: f32 = covers.iter().map(|spring| spring.words_without()).product();
        for (band, work, moment) in &all {
            if let Some(head) = paint::work(&mut pen, band, &self.river, work, *moment) {
                heads.push((band.id, head));
            }
            self.teeth(&mut pen, band, work, *moment);
        }
        // Those on their way to the ground fly above all others.
        let dots = pen.window.scale_factor();
        // In the day all of them stand still together, as one picture of the painter. Elsewhere they
        // are few or move, and then rectangles cost less.
        let standing = self.day.at > 0.01 && self.hand.film.is_none();
        if standing {
            tools.far.begin(dots);
        }
        let river = self.hand.view == View::All;
        for (band, _, moment) in all.iter().filter(|(b, _, _)| b.merges.at > PICTURE) {
            let lies = band.stands.at < 0.05;
            let ground = band
                .picture
                .filter(|_| band.merges.at > 0.99 && band.has_lines());
            if lies && let Some(place) = ground {
                let (left, top) = (band.left.at - 3. * k, band.floor.at - 2. * k);
                let ground = look.ground.opacity(band.shown.at);
                pen.fill(left, top, place.width + 6. * k, 48. * k, ground);
            }
            let flies = !(river && lies);
            match standing {
                true => strokes::picture(&mut |b| tools.far.bar(b), look, k, band, *moment, flies),
                false => strokes::picture(&mut |b| pen.bar(b), look, k, band, *moment, flies),
            }
        }
        if standing {
            tools.far.end(pen.window, self.corner);
        }
        for (band, ..) in &all {
            self.pictures_click(&mut pen, band);
        }
        if self.day.at > 0.02 {
            self.show_day(&mut pen, plan, &all);
        }
        if self.weeks.at > 0.02 {
            let days = self.model.past.days(self.end());
            let place = (axis.line, plan.bottom, width - MARGIN * k);
            let clock = self.clock();
            // Something stands beside the time, so the keys of the days go below it.
            let speaks = self.hand.said(clock).is_some() || self.hand.undoes(clock).is_some();
            let chosen = weeks::Chosen {
                back: self.hand.day_back,
                low: speaks || !self.hand.follows,
            };
            weeks::draw(&mut pen, &days, chosen, place, &self.weeks);
        }
        if words > 0.01 {
            self.around(&mut pen, plan, axis, words);
        }
        let mut page = self.page;
        if let (View::Change(id), true) = (self.hand.view, self.change.at > 0.01)
            && let Some(work) = self.model.find(id)
        {
            let moment = Moment {
                fold: &self.fold,
                model: &self.model,
                past: &self.model.past,
                axis,
                width,
                at: self.on_line(),
                reached: self.reached(work),
                now,
                hand: &self.hand,
                can: self.can,
                answered: None,
                asked: false,
                sums: (0, 0, 0),
                titles: 0.,
                chosen: false,
                one: true,
                slow,
            };
            page = change_page::draw(
                &mut pen,
                work,
                moment,
                &self.top_line,
                plan.bottom,
                self.change.words(),
            );
        }
        if let Some(Field::Find { text, place, found }) = &self.hand.field {
            find_page::draw(
                &mut pen,
                found,
                text,
                *place,
                axis,
                &self.fold,
                self.size,
                self.end(),
                self.finds.words(),
            );
        }
        let mut field = None;
        for (id, question) in &mut questions {
            let now = self.question_now(*id, axis.line, pen.window);
            field = question.draw(&mut pen, now).or(field);
            pen.turns.extend(question.turn());
        }
        if let Some((top, height)) = plan.trouble
            && let Some(trouble) = self.hand.trouble_here()
        {
            let place = (axis.line, top, height, width);
            let unread = self.hand.unread(self.clock()).is_some();
            let works = self.at_work().len();
            trouble::paper(&mut pen, trouble, works, place, self.pick.is_some(), unread);
        }
        if self.hand.view == View::Page {
            self.draw_page(&mut pen, plan);
        }
        let mut lines_of_new = self.lines_of_new;
        if let Some(Field::New { .. }) = &self.hand.field {
            let top = match self.hand.view {
                View::Page => self.setup.drawn.end + 10. * k,
                _ => plan.new_work.unwrap_or(plan.top),
            };
            let (place, lines) = self.draw_new(&mut pen, axis.line, top);
            field = Some(place);
            lines_of_new = lines;
        }
        let end = self.head(&mut pen);
        if plan.trouble.is_some()
            && let Some(second) = &self.hand.second
        {
            trouble::line(&mut pen, &[second], false);
        }
        if plan.trouble.is_none() && !self.hand.sheet && self.hand.film.is_none() {
            let mode = self.with_hand(|hand, world| hand.mode(world));
            let troubles: Vec<_> = self.hand.trouble.iter().chain(&self.hand.second).collect();
            if !troubles.is_empty() {
                trouble::line(&mut pen, &troubles, does(mode, Key::Escape) == Do::Out);
            }
        }
        self.clock_and_line(&mut pen, plan, axis);
        if self.hand.sheet {
            frame::sheet(&mut pen, self.size);
        }
        self.questions = questions;
        self.tools = Some(tools);
        self.page = page;
        let mut has_learnt = false;
        for (id, head) in heads {
            if let Some(band) = self.bands.get_mut(&id)
                && band.words != Some(head)
            {
                band.words = Some(head);
                has_learnt = true;
            }
        }
        let finds = matches!(self.hand.field, Some(Field::Find { .. }));
        let field = field.or(finds.then_some(FieldPlace {
            left: end + 20. * k,
            top: 17. * k,
            width: width * 0.5,
            size: 46. * k,
        }));
        if self.field_place != field {
            self.field_place = field;
            has_learnt = true;
        }
        has_learnt
            | (std::mem::replace(&mut self.lines_of_new, lines_of_new) != lines_of_new)
            | self.questions.values().any(|q| q.wants_room())
            | (self.hand.view == View::Page && self.setup.drawn.height.is_nan())
    }

    /// Where the field goes, and how many lines it has now.
    fn draw_new(&self, pen: &mut Pen, line: f32, top: f32) -> (FieldPlace, usize) {
        let Some(Field::New {
            text,
            project,
            wrong,
        }) = &self.hand.field
        else {
            unreachable!("the field is open");
        };
        let world = World {
            model: &self.model,
            end: self.end(),
            clock: self.clock(),
            rows: &[],
            projects: &self.projects,
            page: self.page,
            can: self.can,
        };
        let typed = (&**text, *project, wrong.as_deref());
        let (x, right) = (line + GUTTER * pen.scale, self.size.0 - MARGIN * pen.scale);
        let size = new_work::size_and_height(pen.scale, 1).0;
        let kind = Type::voice(size, pen.look.ink);
        let lines = lines_of(pen.window, text, kind, right - x - size);
        let place = new_work::draw(pen, &self.hand, &world, typed, x, top, right, lines);
        (place, lines)
    }

    fn show_day(&self, pen: &mut Pen, plan: &Plan, all: &[(&Band, &Work, Moment)]) {
        let k = pen.scale;
        let at = self.hand.at;
        let standing = || {
            all.iter()
                .filter(|(b, ..)| b.merges.goal == 1. && b.shown.goal == 1.)
        };
        let chosen = match self.pick {
            Some(Pick::Work(id)) => Some(id),
            _ => None,
        };
        let below = plan.papers.last();
        let below = below.map(|(_, top, height)| top + height + 14. * k);
        let day = Day {
            model: &self.model,
            hand: &self.hand,
            at,
            line: self.line.at,
            right: self.size.0 - MARGIN * k,
            top: below.unwrap_or(plan.top + ABOVE_ROWS * k),
            bottom: plan.bottom,
            chosen: chosen.or(self.pointed),
            named: day::are_named(standing().map(|(b, ..)| *b), k),
            part: self.day.words(),
        };
        for (band, work, _) in standing() {
            day::picture(pen, band, work, &day);
        }
        let mine = standing().find(|(b, ..)| day.chosen == Some(b.id));
        let end = |band: &Band| band.merged.unwrap_or_default();
        let newest = || standing().max_by(|a, b| end(a.0).total_cmp(&end(b.0)));
        if let Some((_, work, _)) = mine.or_else(newest).filter(|_| !day.named) {
            day::title(pen, work, &day);
        }
        let sum = self.model.past.sum(format::midnight(at, 0), at);
        day::beside(pen, &day, self.at_work().len(), sum);
        if self.hand.film.is_some() {
            let kind = Type::voice(text(15., k), pen.look.dim);
            let base = plan.bottom + 30. * k;
            pen.words("any key ends this", MARGIN * k, base, f32::INFINITY, kind);
        }
    }

    /// ork can begin, and has nothing to do or to show.
    pub(super) fn is_empty(&self) -> bool {
        self.loaded && self.model.works.is_empty() && self.hand.field.is_none()
    }

    /// Those that run and do not wait for him.
    fn at_work(&self) -> Vec<&Work> {
        let (hand, at) = (&self.hand, self.hand.at);
        let asks = |w: &Work| self.questions_now.iter().any(|id| id.work == w.id);
        let runs = |w: &Work| w.runs(at) && !hand.holds.ended(w.id, at) && !hand.holds.keeps_out(w);
        let works = self.model.works.iter();
        works.filter(|w| runs(w) && !asks(w)).collect()
    }

    /// The widest title among the rows, in parts of the size of its letters.
    fn titles(&self, pen: &Pen) -> f32 {
        let k = pen.scale;
        let low = |b: &&Band| b.stays.goal > 0. && !row::has_two_lines(b.height.at, k);
        let works = self.bands.values().filter(low);
        let works = works.filter_map(|b| Some((b, self.model.find(b.id)?)));
        works.fold(0., |most: f32, (band, work)| {
            let size = row::size_of_low(band.height.at, k);
            let kind = Type::voice(size, pen.look.ink).strong();
            most.max(pen.width(&work.facts.title, kind) / size)
        })
    }

    fn moment<'a>(
        &'a self,
        band: &Band,
        work: &'a Work,
        axis: Axis,
        now: f64,
        slow: bool,
    ) -> Moment<'a> {
        let chosen = matches!(self.pick, Some(Pick::Work(id)) if id == band.id);
        let sums = match band.pose {
            Pose::Finished => change::sums(&change::rows(work, self.hand.at)),
            _ => (0, 0, 0),
        };
        let mut given = work.facts.asks.iter().filter_map(|a| self.hand.given(a.id));
        let answered = given
            .next_back()
            .map(|given| match (given.give, given.sent) {
                (Give::Ready(Ready::No), _) => Answered::No,
                (_, false) => Answered::In(given.at + HOLD - self.clock()),
                (_, true) => Answered::Sent,
            });
        let asks = self.questions.values().any(|q| q.ask.id.work == work.id);
        Moment {
            fold: &self.fold,
            model: &self.model,
            past: &self.model.past,
            axis: axis.back(band.behind.at),
            width: self.size.0,
            at: self.hand.at,
            reached: self.reached(work),
            now,
            hand: &self.hand,
            can: self.can,
            answered: answered.filter(|_| self.hand.follows),
            asked: asks,
            sums,
            titles: 0.,
            chosen,
            one: matches!(self.hand.view, View::One(_)),
            slow,
        }
    }

    /// The brake in the hand: at every work that it takes, the line gets a tooth.
    fn teeth(&self, pen: &mut Pen, band: &Band, work: &Work, moment: Moment) {
        let (hand, at) = (&self.hand, self.hand.at);
        // One in force keeps its tooth until the step ends.
        let soon = hand.brake.is_none() && hand.holds.stops_soon(work, at);
        let (notch, part) = match hand.brake.filter(|b| b.takes(work.id)) {
            Some(brake) => (brake.notch, self.brakes.at),
            None if soon => (Notch::AfterStep, 1.),
            None => return,
        };
        let works = band.height.at > 4. && !band.pose.is_over() && band.merged.is_none();
        let stands = matches!(band.pose, Pose::Paper | Pose::Over);
        if !works || stands || band.shown.at < 0.4 {
            return;
        }
        let held = self.hand.holds.over(work);
        let warning = say::warning(notch, held, work, moment.past, moment.reached);
        let k = pen.scale;
        let width = match warning.tooth {
            Tooth::None => return,
            Tooth::Out(rest) => (rest as f32 / 12.).clamp(4., 26.) * k,
            Tooth::Back(start) => {
                let from = moment.axis.x(self.fold.drawn(start)) - moment.axis.line;
                from.min(-3. * k)
            }
        };
        let height = band.height.at;
        pen.turns.push(Turn {
            top: band.top.at,
            height: height - (6. * k).min(height * 0.2),
            width: width * part,
        });
        if let Tooth::Back(_) = warning.tooth {
            let red = pen.look.red.opacity(0.24 * part);
            let line = moment.axis.line;
            let (left, high) = (line + width, height - (6. * k).min(height * 0.2));
            pen.fill(left, band.top.at, -width, high, red);
        }
    }

    fn pictures_click(&self, pen: &mut Pen, band: &Band) {
        let k = pen.scale;
        if let Some(picture) = band.picture.filter(|p| p.fits && band.merges.goal == 1.)
            && band.shown.at > 0.5
            && (picture.stands || band.has_lines())
        {
            let high = if picture.stands {
                DAY_HEIGHT * k
            } else {
                GROUND_HEIGHT * k
            };
            let (left, top) = (band.left.at - 3. * k, band.floor.at - 6. * k);
            let wide = picture.width + 6. * k;
            pen.places
                .add(left, top, wide, high + 12. * k, Click::Open(band.id));
        }
    }

    /// What stands around the works.
    fn around(&self, pen: &mut Pen, plan: &Plan, axis: Axis, words: f32) {
        let k = pen.scale;
        let at = self.on_line();
        let shown = self.day.words_without() * self.weeks.words_without() * words;
        let one = match self.hand.view {
            View::One(id) => self.model.find(id).filter(|_| self.one.at > 0.5),
            _ => None,
        };
        match one {
            Some(work) => {
                let at = self.reached(work);
                frame::stages(pen, axis, &self.fold, work, at, shown);
            }
            None => frame::times(pen, axis, &self.fold, at, shown),
        }
        let (x, right) = (axis.line + GUTTER * k, self.size.0 - MARGIN * k);
        if !self.loaded {
            if !self.trouble.is_empty() {
                let why = self.trouble.get(1).map_or("", String::as_str);
                frame::nothing_known(pen, x, right, why, shown);
            }
            return;
        }
        if plan.above + plan.below > 0 && !self.jumped {
            let base = plan.bottom + 8. * k;
            frame::out_of_sight(pen, x, base, right, plan.above, plan.below);
        }
        if let Some((top, height)) = plan.free.filter(|_| one.is_none()) {
            let base = top + text(TITLE, k).max(24. * k).min(height / 2. + 6. * k);
            let kind = Type::voice(text(16., k), pen.look.dim.opacity(shown));
            match self.is_empty() {
                true => {
                    let inks = CapInks {
                        key: pen.look.ink.opacity(shown),
                        words: pen.look.mid.opacity(shown),
                    };
                    pen.cap(Key::N, "give it the first work", x, base, inks);
                }
                false => _ = pen.words("A free place", x, base, right - x, kind),
            }
        }
        if plan.unseen > 0 {
            let words = format!("{} more at work.", plan.unseen);
            let kind = Type::voice(text(14., k), pen.look.dim.opacity(shown));
            pen.words(&words, x, plan.bottom, right - x, kind);
        }
        let shown = shown * (1. - self.finished.at);
        if shown < 0.01 {
            return;
        }
        let ground = plan.bottom + GROUND_AT * k;
        // Those without a picture count too.
        let today = |w: &&Work| w.merged(at) && w.facts.ended.is_some_and(|end| end > at - DAY);
        let today = self.model.works.iter().filter(today).count();
        let mut ends: Vec<f32> = Vec::new();
        let lying = self.bands.values();
        for band in lying.filter(|b| b.merged.is_some() && b.shown.at > 0.5) {
            let half = band.picture.map_or(0., |p| p.width / 2.);
            ends.push(band.left.at + half);
        }
        ends.resize(today.max(ends.len()), 0.);
        ends.sort_by(f32::total_cmp);
        frame::ground(pen, axis.line, ground, &ends, shown);
        let base = plan.bottom + 34. * k;
        match self.pointed.and_then(|id| self.model.find(id)) {
            Some(work) => {
                if let Some(band) = self.bands.get(&work.id)
                    && let Some(picture) = band.picture.filter(|_| band.has_lines())
                {
                    let (left, top) = (band.left.at, plan.bottom + 8. * k);
                    pen.fill(left, top, picture.width, 2.4 * k, pen.look.ink);
                }
                frame::pointed(pen, x, base, right, work, shown);
            }
            None => {
                let sum = self.model.past.sum(format::midnight(at, 0), at);
                let ended = match self.hand.view {
                    View::All => self.hand.undecided(&self.model).len(),
                    _ => 0,
                };
                let missing = self.missing.as_ref();
                frame::main_words(pen, x, base, right, sum, ended, missing, shown);
            }
        }
    }

    fn question_now<'a>(&'a self, id: AskId, line: f32, window: &Window) -> Now<'a> {
        let asked = self.asked == Some(id);
        let writes = matches!(self.hand.field, Some(Field::Words(ask)) if ask == id);
        let writes = writes.then(|| {
            let k = super::super::space::scale(self.size.0, self.size.1);
            let kind = Type::voice(text(18., k), gpui_kit::black()).strong();
            let room = self.size.0 - line - (GUTTER + 2. * MARGIN) * k;
            lines_of(window, self.hand.words(id), kind, room)
        });
        Now {
            at: self.hand.at,
            width: self.size.0,
            line,
            on: asked && self.hand.brake.is_none(),
            past: !self.hand.follows,
            page: self.hand.view == View::One(id.work),
            ready: self.hand.ready(id),
            picks: self.hand.picks(id),
            lost: self.hand.lost(id),
            writes,
            words: self.hand.words(id),
            error: self.hand.said(self.clock()),
        }
    }

    /// The headline and the menu. Returns where the headline ends.
    fn head(&self, pen: &mut Pen) -> f32 {
        let k = pen.scale;
        let end = frame::headline(pen, self.size.0, &self.headline());
        let hand = &self.hand;
        let stands = hand.all_stand().is_some() && hand.trouble_here().is_some();
        if hand.field.is_some()
            || hand.brake.is_some()
            || !self.loaded
            || stands
            || hand.film.is_some()
        {
            return end;
        }
        let held = hand.holds.all.is_some();
        let brake = (Key::P, if held { "go on" } else { "pause" });
        let keys: Vec<(Key, &str)> = match hand.view {
            View::Page => Vec::new(),
            View::All => vec![
                (Key::N, "new"),
                (Key::F, "find"),
                (Key::D, "the day"),
                (Key::T, "time"),
                brake,
                (Key::Help, "keys"),
            ],
            // The way out stands beside the trouble.
            View::Day if hand.trouble.is_some() => {
                vec![(Key::D, "two weeks"), (Key::F, "find"), (Key::Help, "keys")]
            }
            View::Weeks => vec![
                (Key::D, "the day"),
                (Key::Escape, "back"),
                (Key::Help, "keys"),
            ],
            View::Day => vec![
                (Key::D, "two weeks"),
                (Key::F, "find"),
                (Key::Escape, "now"),
                (Key::Help, "keys"),
            ],
            _ => vec![(Key::F, "find"), (Key::Help, "keys")],
        };
        let strong = held.then_some(Key::P);
        frame::menu(pen, end + 50. * k, self.size.0, &keys, strong);
        end
    }

    /// The sentence, a quieter one, and the works that ended and wait for him.
    pub(super) fn headline(&self) -> [String; 3] {
        let two = |(first, second): (String, String)| [first, second, String::new()];
        let first = self.hand.view == View::Page && self.hand.page != Stands::Opened;
        if first {
            return two(("Nothing here yet.".into(), String::new()));
        }
        if let Some(trouble) = self.trouble.first() {
            // Without an answer of ork it stands on the page, where it has room.
            let more = self.trouble.get(1).filter(|_| self.loaded);
            let more = more.cloned().unwrap_or_default();
            return two((trouble.clone(), more));
        }
        if !self.loaded {
            return Default::default();
        }
        let hand = &self.hand;
        let at = hand.at;
        let here = self.at_work();
        if let Some(brake) = hand.brake {
            let mine = here
                .iter()
                .filter(|w| brake.takes(w.id) && self.reached(w) == at);
            let lost = mine.map(|w| at - step_start(w, at)).sum();
            return two(say::brake(brake.notch, brake.one, lost));
        }
        if let Some(Field::Find { .. }) = hand.field {
            return two(("Find".into(), String::new()));
        }
        if let Some(trouble) = hand.all_stand() {
            return trouble::headline(trouble, here.len(), None);
        }
        if let View::One(id) | View::Change(id) = hand.view
            && let Some(work) = self.model.find(id)
        {
            if hand.failed(work) {
                return two(("This work ended.".into(), "It was not merged.".into()));
            }
            let page = matches!(hand.view, View::One(_)) && work.merged(at);
            if page && work.is_tried() {
                if let Some(piece) = hand.piece(work).filter(|_| hand.lifted) {
                    return two(say::without_piece(piece.fails.len()));
                }
                return two(say::to_read(work.loose_lines(at)));
            }
        }
        let asking = self.questions_now.len();
        if let Some(trouble) = hand.trouble_here() {
            let runs = |w: &&&Work| hand.holds.stands_at(w, at).is_none();
            let works = here.iter().filter(runs).count();
            let need = (asking > 0).then(|| say::headline(asking, Count::default()).0);
            return trouble::headline(trouble, works, need);
        }
        let mut count = Count {
            queue: self.queue().len(),
            ..Count::default()
        };
        for work in &here {
            let place = matches!(say::doing(work, at).kind, Some(Kind::Place | Kind::Queue));
            let mine = match hand.holds.stands_at(work, at) {
                Some(_) => &mut count.stand,
                None if place => &mut count.wait,
                None if hand.holds.stops_soon(work, at) => &mut count.stop_soon,
                None => &mut count.work,
            };
            *mine += 1;
        }
        let names = matches!(hand.view, View::All | View::Day);
        let names = names && hand.follows && hand.field.is_none() && !hand.sheet;
        let ended = match names {
            true => hand.undecided(&self.model).len(),
            false => 0,
        };
        let (need, second) = say::headline(asking, count);
        if matches!(hand.view, View::Day | View::Weeks) {
            let since = at - DAY;
            let merged = |w: &&Work| w.merged(at) && w.facts.ended > Some(since);
            let merged = self.model.works.iter().filter(merged).count();
            return say::with_ended((need, say::merged_since(merged, since)), ended);
        }
        match hand.holds.all {
            // A brake in force stands first, until he lets go.
            Some(held) if asking == 0 && held.notch == Notch::Now => {
                let second = "p lets all go on.".into();
                say::with_ended((say::braked(held.notch).into(), second), ended)
            }
            Some(held) => {
                let second = match held.notch {
                    _ if asking > 0 => need,
                    Notch::AfterStep => say::still_run(count),
                    _ => second,
                };
                say::with_ended((say::braked(held.notch).into(), second), ended)
            }
            None => say::with_ended((need, second), ended),
        }
    }

    fn clock_and_line(&self, pen: &mut Pen, plan: &Plan, axis: Axis) {
        let k = pen.scale;
        let hand = &self.hand;
        let at = self.on_line();
        let clock = self.clock();
        let over = self.finished.at > 0.5;
        let past = !hand.follows && !over && hand.speed == 0.;
        let shown = hand.film.map(|film| film.time(clock, at));
        let mut words = format::clock(shown.unwrap_or(at));
        let beside = if let Some(Field::Time {
            digits,
            back,
            wrong,
        }) = &hand.field
        {
            let typed = format!("{digits:_<4}");
            words = format!("{}:{}", &typed[..2], &typed[2..]);
            let day = match back {
                0 => "today".into(),
                1 => "yesterday".into(),
                n => format::date(format::midnight(self.end(), *n)),
            };
            Beside::Types(day, wrong.as_deref())
        } else if let Some(brake) = hand.brake {
            let steps = brake.steps(&hand.holds, self.can);
            let chosen = steps.iter().position(|n| *n == brake.notch);
            let words = steps
                .into_iter()
                .map(|n| n.step(brake.one.is_some()))
                .collect();
            Beside::Brake(words, chosen)
        } else if let Some(said) = hand.said(clock) {
            Beside::Says(said)
        } else if past {
            let ago = say::length(self.end() - hand.at);
            let day = format::midnight(self.end(), 0);
            let yesterday = hand.at < day;
            Beside::Ago(match yesterday {
                true => format!("{}, {ago} ago", format::moment(hand.at, self.end())),
                false => format!("{ago} ago"),
            })
        } else if let Some((what, left)) = hand.undoes(clock) {
            Beside::Undo(what, left)
        } else {
            Beside::Nothing
        };
        let right = self.size.0 - MARGIN * k;
        frame::clock(pen, axis.line, right, &words, beside);
        let bottom = match self.day.at.max(self.weeks.at) > 0.5 {
            true => plan.bottom,
            false if self.finished.at > 0.5 || self.change.at > 0.5 => plan.bottom + 56. * k,
            false => plan.bottom + 62. * k,
        };
        let turns = std::mem::take(pen.turns);
        pen.line(axis.line, (TOP - 4.) * k, bottom, &turns, past);
        let silent =
            |b: &&Band| b.silent && b.stays.at > 0.5 && !b.pose.is_open() && b.let_in.at < 0.01;
        for band in self.bands.values().filter(silent) {
            pen.line_waits(axis.line, band.top.at, band.height.at - 6. * k);
        }
    }
}
