//! Where he looks and what he has under the hand: the views, the rows, the time on the line.
use super::super::change;
use super::super::weeks::day_beside;
use super::*;

const LONG_AWAY: Time = 3600.;
/// Lines for one press of an arrow.
const LINES: i32 = 5;
const LINES_OF_CHANGE: usize = 3;

impl Hand {
    /// The work that has the window.
    pub fn opened(&self) -> Option<u32> {
        match self.view {
            View::One(id) | View::Change(id) => Some(id),
            _ => None,
        }
    }

    pub(super) fn list(&self, world: &World) -> Vec<Pick> {
        let asks = self.asks(world).into_iter().map(|a| Pick::Ask(a.id));
        asks.chain(world.rows.iter().map(|id| Pick::Work(*id)))
            .collect()
    }

    /// What the user has under the hand. A question is there by itself.
    pub fn pick(&self, world: &World) -> Option<Pick> {
        if !matches!(self.view, View::All | View::Day) {
            return None;
        }
        let there = |pick: &Pick| self.list(world).contains(pick);
        let stops = self.trouble_here().is_some_and(|t| !t.sort.lets_work());
        let open = || self.open_ask(world).filter(|_| self.follows && !stops);
        let can_be = |pick: &Pick| !stops || matches!(pick, Pick::Work(_));
        self.chosen
            .filter(can_be)
            .filter(there)
            .or_else(|| open().map(|a| Pick::Ask(a.id)))
    }

    /// The work that the brake for one takes.
    pub(super) fn at_hand(&self, world: &World) -> Option<u32> {
        match (self.view, self.pick(world)) {
            (View::One(id) | View::Change(id), _) => Some(id),
            (_, Some(Pick::Work(id))) => Some(id),
            (_, Some(Pick::Ask(id))) => Some(id.work),
            (_, None) => None,
        }
    }

    pub(super) fn page<'a>(&self, world: &World<'a>) -> Option<&'a Work> {
        match self.view {
            View::One(id) => world.work(id),
            _ => None,
        }
    }

    pub fn go_to(&mut self, at: Time, world: &World) {
        let start = world.model.span().map_or(at, |s| s.0);
        self.at = at.clamp(start.min(world.end), world.end);
        self.follows = at >= world.end;
        self.speed = 0.;
    }

    pub(super) fn now(&mut self, world: &World) {
        self.go_to(world.end, world);
    }

    pub fn open(&mut self, id: u32) {
        if matches!(self.view, View::All | View::Day) {
            self.came_from = self.view;
        }
        self.view = View::One(id);
        self.seen.insert(id);
        self.chosen = Some(Pick::Work(id));
        self.piece = 0;
        self.lifted = false;
    }

    /// The hand goes to a question or a work, by the mouse.
    pub fn take(&mut self, pick: Pick) {
        self.chosen = Some(pick);
        if let Pick::Ask(id) = pick {
            self.open = Some(id);
            match self.view {
                View::One(work) if work != id.work => self.view = View::All,
                _ => {}
            }
        }
    }

    pub(super) fn enter(&mut self, world: &World) {
        if let View::One(id) = self.view {
            self.view = View::Change(id);
            self.top_line = 0;
            return;
        }
        let id = self.at_hand(world);
        let first = || world.rows.first().copied();
        match id.or_else(first) {
            Some(id) => self.open(id),
            None => self.say(world, "Nothing is here to go into."),
        }
    }

    pub(super) fn out(&mut self) {
        if self.trouble.is_some() && self.view != View::All {
            // Out of everything, to where it can be repaired.
            self.view = View::All;
            self.chosen = None;
        }
        match self.view {
            View::Change(id) => self.view = View::One(id),
            View::One(_) => self.view = self.came_from,
            View::Weeks => self.view = View::Day,
            // The window closes its pages itself.
            View::Page => {}
            View::Day => {
                self.view = View::All;
                self.chosen = None;
            }
            View::All => self.chosen = None,
        }
    }

    /// The brake is drawn on the works, and the whole change covers them.
    pub(super) fn leave_change(&mut self) {
        match self.view {
            View::Change(id) => self.view = View::One(id),
            View::Day | View::Weeks => self.view = View::All,
            _ => {}
        }
    }

    pub(super) fn move_by(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        if let View::One(_) = self.view {
            return self.lines(by, world, effects);
        }
        if self.view == View::Weeks {
            return self.other_day(by, world);
        }
        let list = self.list(world);
        let Some(last) = list.len().checked_sub(1) else {
            return;
        };
        let here = self.pick(world);
        let here = here.and_then(|p| list.iter().position(|q| *q == p));
        let next = match here {
            Some(place) => (place as i32 + by).clamp(0, last as i32) as usize,
            None if by > 0 => 0,
            None => last,
        };
        self.take(list[next]);
    }

    /// After an hour or more he sees what became of it, when there is anything: the day, and the works
    /// that lead to it where things may move.
    pub fn came_back(&mut self, left: Time, moves: bool, world: &World) {
        let busy = self.view != View::All || self.field.is_some() || self.brake.is_some();
        let since = |at: Time| left < at && at <= world.end;
        let ended = |w: &Work| w.facts.ended.is_some_and(since);
        let asks = self.asks(world).iter().any(|a| since(a.from));
        if world.end - left >= LONG_AWAY && !busy && (asks || world.model.works.iter().any(ended)) {
            self.now(world);
            self.chosen = None;
            self.view = View::Day;
            let begin = world.clock;
            self.film = moves.then_some(Film { begin, left });
        }
    }

    /// Goes to the next day on which something was spent.
    pub(super) fn other_day(&mut self, by: i32, world: &World) {
        let days = world.model.past.days(world.end);
        match day_beside(&days, self.day_back, by) {
            Some(back) => self.day_back = back,
            None if by > 0 => self.say(world, "This is today."),
            None => self.say(world, "ork knows nothing before this."),
        }
    }

    pub(super) fn lines(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        match self.view {
            View::Change(_) => self.scroll_change(by as isize * LINES_OF_CHANGE as isize, world),
            _ => effects.push(Effect::Lines(by * LINES)),
        }
    }

    pub fn scroll_change(&mut self, by: isize, world: &World) {
        let last = self.last_top(world);
        self.top_line = self.top_line.saturating_add_signed(by).min(last);
    }

    /// The first line in sight when the end of the change is.
    fn last_top(&self, world: &World) -> usize {
        let View::Change(id) = self.view else {
            return 0;
        };
        let rows = world.work(id).map_or(0, |w| change::rows(w, self.at).len());
        rows.saturating_sub(world.page.max(1))
    }

    pub(super) fn next_file(&mut self, world: &World) {
        let View::Change(id) = self.view else {
            return;
        };
        let rows = world.work(id).map(|w| change::rows(w, self.at));
        let rows = rows.unwrap_or_default();
        let last = self.last_top(world);
        let next = rows
            .iter()
            .enumerate()
            .skip(self.top_line + 1)
            .find(|(_, r)| r.is_file())
            .map(|(place, _)| place.min(last));
        // After the last file comes the first one again.
        self.top_line = next.filter(|n| *n > self.top_line).unwrap_or(0);
    }

    pub(super) fn next_event(&mut self, forward: bool, world: &World) {
        let all = world.model.works.iter().flat_map(Work::decisions);
        let next = match forward {
            true => all.filter(|t| *t > self.at + 1.).min_by(Time::total_cmp),
            false => all.filter(|t| *t < self.at - 1.).max_by(Time::total_cmp),
        };
        match next {
            Some(at) => self.go_to(at, world),
            None if forward => self.now(world),
            None => self.say(world, "ork knows nothing before this."),
        }
        if matches!(self.view, View::Day | View::Weeks) {
            self.view = View::All;
        }
    }

    pub fn piece<'a>(&self, work: &'a Work) -> Option<&'a Piece> {
        work.in_order().get(self.piece).copied()
    }

    pub(super) fn piece_by(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        let many = self.page(world).map_or(0, |w| w.pieces.len()) as i32;
        match many {
            0 => effects.push(Effect::Lines(by * LINES)),
            _ => self.piece = (self.piece as i32 + by).rem_euclid(many) as usize,
        }
    }

    /// What was found in this work, while the user looks at it.
    pub fn hit(&self, work: u32) -> Option<&Hit> {
        let (hit, at) = self.hit.as_ref()?;
        (hit.work == work && *at == self.at && self.view == View::One(work)).then_some(hit)
    }
}
