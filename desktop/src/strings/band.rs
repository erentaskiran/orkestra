//! One work in the window: where it is on its way to, and its lines with what just happened to them.
use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};

use super::axis::Fold;
use super::lens::{Lens, Row, Wish};
use super::live::{Live, choose};
use super::look::*;
use super::model::{Proof, Time, Work};
use super::motion::{Spring, ease, mix};
use super::river::mass;
use super::row::line_of_row;
use super::source::{LineId, NEVER};
use super::space::{Picture, Pose, Spot};

/// One line as it is drawn. Times are on the drawn scale.
pub struct Thread {
    pub id: LineId,
    /// Its file, in the order of the work.
    pub source: usize,
    pub stands: bool,
    pub broken: bool,
    pub held: bool,
    /// It is in the piece that is taken away, or in a test that fails without it.
    pub out: bool,
    pub falls: bool,
    pub proof: Proof,
    /// When it was written, in the time of the work, and whether that edit wrote only a few.
    pub born: Time,
    pub few: bool,
    /// Where each proof begins; NEVER for those that the line does not have.
    pub climb: [f64; 5],
    pub died: f64,
    /// Letters of space at its start, and letters after it.
    pub indent: u16,
    pub letters: u16,
}

impl Thread {
    fn is_blank(&self) -> bool {
        self.letters == 0
    }

    /// The part of a row that it takes.
    fn weight(&self) -> f32 {
        if self.is_blank() { BLANK_ROW } else { 1. }
    }
}

pub struct Band {
    pub id: u32,
    pub pose: Pose,
    pub top: Spring,
    pub height: Spring,
    /// 1 when it shows code.
    pub open: Spring,
    /// 1 for the work that the user has opened.
    pub large: Spring,
    /// 1 when it has the window for itself.
    pub alone: Spring,
    pub row: Spring,
    around: Spring,
    /// Where the hand lies in the band, and at which line it is.
    centre: Spring,
    middle: Spring,
    /// 1 when it is there at all.
    pub shown: Spring,
    /// 1 while it has a row, or words anywhere else right of the line.
    pub stays: Spring,
    /// The lines of code in its row, and how high all others are together.
    pub live: Live,
    block: Spring,
    /// 1 while its strings are a part of the river, and how many lines fill its row there.
    pub flows: Spring,
    pub mass: Spring,
    /// 1 while a test really runs on it, and since when, on the clock of the window.
    pub trembles: Spring,
    tested: Option<f64>,
    /// One string stands for as many neighbours as fill this.
    pub group: f32,
    /// Its command has given no sign for long, so the line has gaps beside it.
    pub silent: bool,
    /// How far its strings end before the line, in seconds: it stands still.
    pub behind: Spring,
    /// 0 is strings, 1 is the picture of a merged work.
    pub merges: Spring,
    /// 0 lies on the ground, 1 stands in the day.
    pub stands: Spring,
    pub left: Spring,
    pub floor: Spring,
    pub picture: Option<Picture>,
    /// How far its picture is built while the way back is shown.
    pub built: f32,
    /// When it was merged.
    pub merged: Option<Time>,
    pub threads: Vec<Thread>,
    pub rows: Vec<Row>,
    /// The height of the words above the opened code, from the last frame.
    pub words: Option<f32>,
    /// 1 when the piece is out.
    pub lift: Spring,
    /// How far the line has gone round one of the ways out of an ended work.
    pub let_in: Spring,
    /// A line that the user has put into the middle.
    pub chosen: Option<f32>,
    /// Lines with words under them, and how high these are.
    pub notes: Vec<(LineId, f32)>,
    wishes: Vec<Wish>,
    /// It has just become the page of a merged work. Its lines stand at their place at once.
    settles: bool,
    at: Time,
    until: Time,
    edition: u64,
    /// The scale of time on which its lines lie.
    fold: u64,
    /// How often its lines were read again.
    reads: u64,
    /// What happened to a line while someone watched, and when, on the clock of the window.
    births: HashMap<LineId, f64>,
    deaths: HashMap<LineId, f64>,
    gains: HashMap<LineId, (Proof, f64)>,
    breaks: HashMap<LineId, f64>,
    pluck: Option<f64>,
    hits: HashMap<usize, f64>,
    known_hits: usize,
}

/// From here on the lines of a merged work are as good as on the ground, and its row closes.
const LANDED: f32 = 0.97;

impl Band {
    pub fn new(id: u32) -> Self {
        let still = Spring::new(0.);
        Self {
            id,
            pose: Pose::Thin,
            top: still,
            height: still,
            open: still,
            large: still,
            alone: still,
            row: Spring::new(ROW_OPEN),
            around: Spring::new(3.),
            centre: still,
            middle: still,
            shown: still,
            stays: still,
            live: Live::default(),
            block: still,
            flows: still,
            mass: still,
            trembles: still,
            tested: None,
            group: GROUP,
            silent: false,
            behind: still,
            merges: still,
            stands: still,
            left: still,
            floor: still,
            picture: None,
            built: 1.,
            merged: None,
            threads: Vec::new(),
            rows: Vec::new(),
            words: None,
            lift: still,
            let_in: still,
            chosen: None,
            notes: Vec::new(),
            wishes: Vec::new(),
            settles: false,
            at: Time::NEG_INFINITY,
            until: Time::NEG_INFINITY,
            edition: 0,
            fold: 0,
            reads: 0,
            births: HashMap::new(),
            deaths: HashMap::new(),
            gains: HashMap::new(),
            breaks: HashMap::new(),
            pluck: None,
            hits: HashMap::new(),
            known_hits: 0,
        }
    }

    /// Where it wants to be from now on. One that was not there comes in at its place.
    pub fn go(&mut self, spot: Spot, scale: f32) {
        let comes = self.shown.at < 0.02 && self.stays.at < 0.02;
        self.shown.goal = 1.;
        match spot {
            Spot::Row { top, height, pose } => {
                self.stays.goal = 1.;
                if self.pose != pose {
                    self.settles = pose == Pose::Finished;
                    self.pose = pose;
                    self.chosen = None;
                    self.words = None;
                }
                self.top.goal = top;
                self.height.goal = height;
                self.open.goal = f32::from(u8::from(pose.has_code()));
                self.large.goal = f32::from(u8::from(pose.is_open()));
                self.alone.goal = f32::from(u8::from(pose.is_alone()));
                self.flows.goal = f32::from(u8::from(pose.flows()));
                // A row whose work is over is also a picture, which comes after it.
                self.merges.goal = 0.;
                self.lens(height, scale);
                if comes || self.stays.at < 0.02 {
                    self.top.jump(top);
                    self.height.jump(height);
                    self.block.jump(self.block.goal);
                    self.flows.jump(self.flows.goal);
                }
                if comes {
                    self.merges.jump(0.);
                }
            }
            Spot::Picture(picture) => {
                self.merges.goal = 1.;
                self.stands.goal = f32::from(u8::from(picture.stands));
                self.left.goal = picture.left;
                self.floor.goal = picture.top;
                self.shown.goal = f32::from(u8::from(picture.fits));
                self.picture = Some(picture);
                if comes || self.merges.at == 0. {
                    self.left.jump(picture.left);
                    self.floor.jump(picture.top);
                    self.stands.jump(self.stands.goal);
                }
                if comes {
                    self.merges.jump(1.);
                }
            }
        }
    }

    fn lens(&mut self, height: f32, scale: f32) {
        self.block.goal = match self.pose {
            Pose::Tail(_) => BLOCK * scale,
            _ if height < 30. => height - 3.,
            _ => height - 12. * scale,
        }
        .max(2.);
        if self.silent && self.pose.is_open() {
            // The words about its command stand in the place of the code.
            self.around.goal = 0.;
            self.row.goal = LOOSE_ROW_OF_ONE * scale;
            self.centre.goal = height / 2.;
            return;
        }
        let (row, around) = match self.pose {
            Pose::Open | Pose::Alone => (ROW_OF_ONE, None),
            Pose::Finished => (ROW_OF_FINISHED, Some(AROUND_FINISHED)),
            _ => {
                self.around.goal = 3.;
                self.centre.goal = height / 2.;
                return;
            }
        };
        let (row, head) = (row * scale, self.head(scale));
        let fits = || ((height - head - 10. * scale) / row / 2.).floor() - 1.2;
        let around = around.unwrap_or_else(fits);
        let around = around.clamp(AROUND_LEAST, AROUND_MOST);
        self.row.goal = row;
        self.around.goal = around;
        self.centre.goal = head + (around + 1.3) * row;
    }

    /// Lines of it are known, so that there is a picture of its text.
    pub fn has_lines(&self) -> bool {
        self.threads.iter().any(|t| t.stands)
    }

    /// Its lines have come to the ground, so its row may go to another work.
    pub fn has_landed(&self) -> bool {
        self.merges.at > LANDED
    }

    pub fn leave(&mut self) {
        self.shown.goal = 0.;
        self.leave_row();
    }

    pub fn leave_row(&mut self) {
        self.stays.goal = 0.;
        self.open.goal = 0.;
    }

    /// Height of the words above the code of an opened work.
    pub fn head(&self, scale: f32) -> f32 {
        self.words.unwrap_or(HEAD_BEFORE_ANY * scale)
    }

    /// The part of its row that the strings fill, from top to bottom.
    pub fn body(&self, scale: f32) -> (f32, f32) {
        let (top, height) = (self.top.at, self.height.at);
        let gap = (ROW_GAP * scale).min(height * 0.18) / 2.;
        (top + gap, top + height - gap)
    }

    /// The foot of the letters of a line of code in a row: they stand at its bottom.
    pub fn base_of(&self, place: usize, scale: f32) -> f32 {
        let (count, high) = (self.live.lines.len().max(1), line_of_row(scale));
        let below = count as f32 - place as f32 - 0.5;
        self.body(scale).1 - below * high + 4.8 * scale
    }

    /// A test begins, or ends. Where all have passed, one pull runs back through the strings.
    pub fn test(&mut self, runs: bool, passed: bool, now: f64) {
        self.trembles.goal = f32::from(u8::from(runs));
        if runs {
            self.tested.get_or_insert(now);
        } else if self.tested.take().is_some() && passed {
            self.pluck = Some(now);
        }
    }

    /// How high its strings tremble, in pixels.
    pub fn tremble(&self, now: f64) -> f32 {
        let age = self.tested.map_or(60., |start| now - start);
        self.trembles.at * tremble(age as f32)
    }

    fn springs(&mut self) -> [(&mut Spring, f32); 22] {
        let stands = self.picture.is_some_and(|p| p.stands);
        let left = if stands { SPRING } else { SPRING_GROUND };
        [
            (&mut self.top, SPRING),
            (&mut self.height, SPRING),
            (&mut self.open, SPRING),
            (&mut self.large, SPRING),
            (&mut self.alone, SPRING),
            (&mut self.row, SPRING),
            (&mut self.around, SPRING),
            (&mut self.centre, SPRING),
            (&mut self.middle, SPRING_LENS),
            (&mut self.shown, SPRING),
            (&mut self.stays, SPRING),
            (&mut self.block, SPRING),
            (&mut self.flows, SPRING),
            (&mut self.mass, SPRING_MASS),
            (&mut self.trembles, SPRING_TREMBLE),
            (&mut self.behind, SPRING_AFTER_STOP),
            (&mut self.merges, SPRING_MERGE),
            (&mut self.stands, SPRING_DAY),
            (&mut self.left, left),
            (&mut self.floor, SPRING),
            (&mut self.lift, SPRING_LIFT),
            (&mut self.let_in, SPRING_LET_IN),
        ]
    }

    pub fn step(&mut self, seconds: Option<f32>) {
        // While it stands still, the line goes on without it.
        if self.behind.goal > self.behind.at {
            self.behind.jump(self.behind.goal);
        }
        for (spring, rate) in self.springs() {
            spring.step(seconds, rate);
        }
    }

    pub fn moves(&mut self, now: f64) -> bool {
        let moves = self.springs().iter().any(|(s, _)| s.moves());
        moves || self.trembles.at > 0. || self.live.moves(now) || self.fresh(now)
    }

    /// Forgets what is long enough ago, and says whether something is left.
    fn fresh(&mut self, now: f64) -> bool {
        self.births.retain(|_, start| now - *start < GROW);
        self.deaths.retain(|_, start| now - *start < GROW);
        self.gains.retain(|_, (_, start)| now - *start < GAIN);
        self.breaks.retain(|_, start| now - *start < SNAP);
        self.pluck.take_if(|start| now - *start >= PLUCK);
        self.hits.retain(|_, start| now - *start < STRIKE);
        !(self.births.is_empty()
            && self.deaths.is_empty()
            && self.gains.is_empty()
            && self.breaks.is_empty()
            && self.pluck.is_none()
            && self.hits.is_empty())
    }

    /// Takes the lines as they are at a time. `watched` is false after a jump in time: then nothing
    /// has just happened.
    pub fn look(&mut self, work: &Work, fold: &Fold, at: Time, now: f64, watched: bool) {
        let watched = watched && self.at.is_finite() && self.at <= at;
        let moved = self.edition != work.edition || self.fold != fold.mark();
        if moved || at < self.at || self.until <= at {
            self.read(work, fold, at, now, watched);
        }
        self.at = at;
        self.middle.goal = self.filled(self.chosen.unwrap_or_else(|| self.hand(work, at)));
        if !watched && !self.pose.is_open() || self.settles && self.has_lines() {
            self.middle.jump(self.middle.goal);
            self.settles = false;
        }
        if let Pose::Tail(lines) = self.pose {
            let lines = choose(&self.threads, work, lines.into());
            self.live.show(lines, now, watched);
        }
        let at_hand = match self.pose {
            Pose::Tail(_) => self.live.lines.len(),
            _ => 0,
        };
        self.mass.goal = mass(&self.threads, at_hand);
        if !watched || self.mass.at == 0. {
            self.mass.jump(self.mass.goal);
        }
    }

    fn read(&mut self, work: &Work, fold: &Fold, at: Time, now: f64, watched: bool) {
        let before = std::mem::take(&mut self.threads);
        let middle = self.middle.at as usize;
        let held = before.get(middle).map(|t| t.id);
        self.until = work.next_change(at);
        self.edition = work.edition;
        self.fold = fold.mark();
        self.reads += 1;
        self.threads = threads(work, fold, at);
        // New lines above the middle do not push it away.
        let place = self.threads.iter().position(|t| Some(t.id) == held);
        if let Some(place) = place {
            self.middle.at += place as f32 - middle as f32;
        }
        let hits = work.hits.partition_point(|h| h.at <= at);
        if watched {
            self.notice(&before, now);
            for hit in self.known_hits..hits {
                self.hits.insert(hit, now);
            }
        } else {
            self.births.clear();
            self.deaths.clear();
            self.gains.clear();
            self.breaks.clear();
            self.pluck = None;
            self.hits.clear();
        }
        self.known_hits = hits;
    }

    fn notice(&mut self, before: &[Thread], now: f64) {
        let before: HashMap<LineId, &Thread> = before.iter().map(|t| (t.id, t)).collect();
        for (i, thread) in self.threads.iter().enumerate() {
            let Some(old) = before.get(&thread.id) else {
                self.births.insert(thread.id, now);
                continue;
            };
            if old.stands && !thread.stands {
                self.deaths.insert(thread.id, now);
            }
            if thread.broken && !old.broken {
                self.breaks.insert(thread.id, now);
            }
            if thread.proof > old.proof {
                let away = f64::from((i as f32 - self.middle.at).abs()).min(60.);
                self.gains
                    .insert(thread.id, (old.proof, now + away * GAIN_ROW));
            }
        }
    }

    /// Where the agent has its hand: in the largest run of lines that it wrote last. A failing test
    /// or a hit is more important.
    fn hand(&self, work: &Work, at: Time) -> f32 {
        if self.pose == Pose::Alone
            && let Some(broken) = self.threads.iter().position(|t| t.broken)
        {
            return broken as f32;
        }
        let born = |t: &Thread| {
            if t.stands {
                work.lines[t.id as usize].born
            } else {
                NEVER
            }
        };
        let last = self.threads.iter().map(born).filter(|b| *b < NEVER);
        let last = last.fold(Time::NEG_INFINITY, Time::max);
        let past = &work.hits[..work.hits.partition_point(|h| h.at <= at)];
        let hit = past
            .iter()
            .rfind(|h| h.is_found() && h.at >= last && !h.lines.is_empty());
        let hit = hit.and_then(|h| self.threads.iter().position(|t| t.id == h.lines[0]));
        if let Some(hit) = hit {
            return hit as f32;
        }
        let (mut best, mut run) = ((0, 0), (0, 0));
        for (i, thread) in self.threads.iter().enumerate() {
            run = match born(thread) == last {
                true if run.0 + run.1 == i => (run.0, run.1 + 1),
                true => (i, 1),
                false => continue,
            };
            if run.1 > best.1 {
                best = run;
            }
        }
        (best.0 + (best.1 / 2).min(5)) as f32
    }

    /// Near an end of the code the hand moves inwards, so that the lens stays filled.
    fn filled(&self, hand: f32) -> f32 {
        if !self.pose.is_open() {
            return hand;
        }
        let need = self.around.goal;
        let threads = &self.threads;
        let hand = (hand.max(0.) as usize).min(threads.len().saturating_sub(1));
        let Some((upper, lower)) = threads.split_at_checked(hand + 1) else {
            return 0.;
        };
        let above = upper.iter().filter(|t| t.stands).count();
        let missing = need.ceil() as usize;
        let missing = missing.saturating_sub(above);
        let lower = lower.iter().enumerate().filter(|(_, t)| t.stands);
        if missing > 0 {
            let place = lower.take(missing).last();
            return (hand + place.map_or(0, |(i, _)| i + 1)) as f32;
        }
        let below: f32 = lower.map(|(_, t)| t.weight()).sum();
        let mut up = need - below - LENS_ABOVE;
        let mut place = hand;
        for (i, thread) in upper.iter().enumerate().rev().filter(|(_, t)| t.stands) {
            let left = upper[..=i].iter().filter(|t| t.stands).count();
            if up <= 0. || (left as f32) < need * 0.7 {
                break;
            }
            place = i;
            up -= thread.weight();
        }
        place as f32
    }

    /// The piece that is chosen in a merged work: its lines, and those of the tests that need it.
    pub fn piece(&mut self, lines: &[LineId], tests: &[LineId]) {
        for thread in &mut self.threads {
            thread.out = lines.contains(&thread.id);
            thread.falls = tests.contains(&thread.id);
        }
        let middle = lines.get(lines.len() / 2);
        self.show(middle.copied());
    }

    /// Puts a line into the middle.
    pub fn show(&mut self, id: Option<LineId>) {
        let place = self.threads.iter().position(|t| Some(t.id) == id);
        self.chosen = place.map(|p| p as f32).or(self.chosen);
    }

    /// The same, and at once: something that is on its way arrives there.
    pub fn show_now(&mut self, id: LineId) {
        if let Some(place) = self.threads.iter().position(|t| t.id == id) {
            self.middle.jump(place as f32);
        }
    }

    /// The middle of the row of a line in the window.
    pub fn place_of(&self, id: LineId) -> Option<f32> {
        let place = self.threads.iter().position(|t| t.id == id)?;
        self.rows.get(place).map(Row::middle)
    }

    /// The line under which the words about a line stand: itself, or when it is gone the one above.
    pub fn under(&self, id: LineId) -> Option<usize> {
        let place = self.threads.iter().position(|t| t.id == id)?;
        let mut above = self.threads[..=place].iter().rposition(|t| t.stands);
        above = above.or(self.threads.iter().position(|t| t.stands));
        above.or(Some(place))
    }

    /// Puts another line into the middle, so many further down.
    pub fn scroll(&mut self, by: f32) {
        let last = self.threads.len().saturating_sub(1) as f32;
        self.chosen = Some((self.middle.goal + by).clamp(0., last));
    }

    /// Lays the lines into the band, below its words.
    pub fn lay(&mut self, now: f64, scale: f32) {
        let open = self.open.at;
        let age =
            |start: Option<&f64>| start.map_or(1., |s| ((now - s) / GROW).clamp(0., 1.) as f32);
        let notes: Vec<(usize, f32)> = self
            .notes
            .iter()
            .filter_map(|(id, high)| Some((self.under(*id)?, *high)))
            .collect();
        self.wishes.clear();
        let tail = matches!(self.pose, Pose::Tail(_));
        let lives = |id: LineId| self.live.place(id).filter(|_| tail);
        for (i, thread) in self.threads.iter().enumerate() {
            let full = match lives(thread.id) {
                Some(_) => open,
                None => thread.weight(),
            };
            let gone = age(self.deaths.get(&thread.id));
            let weight = match thread.stands {
                true => full * age(self.births.get(&thread.id)),
                false => DEAD_ROW * open + (full - DEAD_ROW * open) * (1. - gone),
            };
            self.wishes.push(Wish {
                weight,
                opens: thread.stands || gone < 1.,
                note: notes.iter().filter(|n| n.0 == i).map(|n| n.1).sum::<f32>() * self.alone.at,
            });
        }
        let height = self.height.at;
        let alone = if self.pose.is_alone() {
            LOOSE_ROW_OF_ONE
        } else {
            LOOSE_ROW
        };
        let lens = Lens {
            middle: self.middle.at,
            around: self.around.at,
            edges: [LENS_ABOVE, LENS_BELOW],
            row: self.row.at,
            open,
            centre: self.centre.at,
            height: mix(self.block.at, (height - 14. * scale).max(0.), open),
            loose: alone * scale,
        };
        lens.lay(&self.wishes, &mut self.rows);
        let top = self.top.at + (4. * scale).min(height * 0.08);
        for row in &mut self.rows {
            row.top += top;
        }
        // The string of a line that stands in the row lies at the height of its letters.
        let high = STRING_OF_ROW * scale;
        for (i, thread) in self.threads.iter().enumerate() {
            if let Some(place) = lives(thread.id) {
                let middle = self.base_of(place, scale) - 4.5 * scale;
                let row = &mut self.rows[i];
                row.top = mix(middle - high / 2., row.top, open);
                row.height = mix(high, row.height, open);
            }
        }
    }

    /// How far the string of a failing test has sprung back.
    pub fn snapped(&self, id: LineId, now: f64) -> f32 {
        let start = self.breaks.get(&id);
        start.map_or(1., |start| ease(((now - start) / SNAP) as f32))
    }

    /// How far the strings of the failing tests have let go of the line.
    pub fn let_go(&self, now: f64) -> f32 {
        let mut broken = self.threads.iter().filter(|t| t.broken);
        broken.next().map_or(0., |t| self.snapped(t.id, now))
    }

    /// The same number means the same strings in the river.
    pub fn form(&self, now: f64) -> u64 {
        let mut form = DefaultHasher::new();
        let page = self.pose.is_open();
        let springs = [
            &self.top,
            &self.height,
            &self.shown,
            &self.flows,
            &self.mass,
            &self.behind,
            &self.merges,
        ];
        let numbers = springs.map(|s| s.at.to_bits());
        let moves = (self.trembles.at > 0., self.plucked(now).is_some());
        let lines = (&self.live.lines, self.let_go(now).to_bits());
        (
            self.id,
            self.reads,
            page,
            self.pose.flows(),
            numbers,
            moves,
            lines,
        )
            .hash(&mut form);
        for row in self.rows.iter().filter(|_| page) {
            (row.top.to_bits(), row.height.to_bits()).hash(&mut form);
        }
        form.finish()
    }

    /// Seconds since a run of tests has passed.
    pub fn plucked(&self, now: f64) -> Option<f32> {
        self.pluck
            .map(|start| (now - start) as f32)
            .filter(|age| *age < PLUCK as f32)
    }

    /// How much of its words can be read: they are silent while their row moves fast.
    pub fn voice(&self, scale: f32) -> f32 {
        if self.pose.is_open() {
            return 1.;
        }
        let speed = self.top.speed().abs() / scale;
        1. - ease((speed - SILENT_FROM) / (SILENT - SILENT_FROM))
    }

    /// The weight of the letters of a line, also while it gains.
    pub fn weight(&self, thread: &Thread, now: f64) -> f32 {
        let rests = WEIGHT[thread.proof as usize];
        let Some(&(before, start)) = self.gains.get(&thread.id) else {
            return rests;
        };
        let part = ((now - start) / GAIN) as f32;
        if part <= 0. {
            return WEIGHT[before as usize];
        }
        let from = WEIGHT[before as usize];
        let part = part.min(1.);
        let over = (std::f32::consts::PI * part).sin() * GAIN_OVER * part;
        from + (rests - from) * ease(part * 1.6) + over
    }

    /// How far the stroke of a hit is on its way.
    pub fn stroke(&self, hit: usize, now: f64) -> f32 {
        let start = self.hits.get(&hit);
        start.map_or(1., |start| ease(((now - start) / STRIKE) as f32))
    }
}

pub fn threads(work: &Work, fold: &Fold, at: Time) -> Vec<Thread> {
    let code = work.code(at);
    let broken: Vec<LineId> = work.broken(at).collect();
    let drawn = |t: Time| if t == NEVER { NEVER } else { fold.drawn(t) };
    // What an agent only saw is no string: nobody knows its origin.
    let own = work.grown(at).filter(|(_, id)| work.own(*id));
    let thread = |(source, id): (usize, LineId)| {
        let line = &work.lines[id as usize];
        let text = line.text.trim_start();
        let climb = work
            .climb(id)
            .map(|t| if t <= at { drawn(t) } else { NEVER });
        Thread {
            id,
            source,
            stands: line.stands(at),
            broken: broken.contains(&id),
            held: line.held,
            out: false,
            falls: false,
            proof: work.proof(&code, id),
            born: line.born,
            few: false,
            climb,
            died: drawn(line.died.min(at)),
            indent: (line.text.len() - text.len()).min(200) as u16,
            letters: text.chars().count().min(400) as u16,
        }
    };
    let mut threads: Vec<Thread> = own.map(thread).collect();
    let mut edits: HashMap<u64, usize> = HashMap::new();
    for thread in &threads {
        *edits.entry(thread.born.to_bits()).or_default() += 1;
    }
    for thread in &mut threads {
        thread.few = edits[&thread.born.to_bits()] <= HOT_LETTERS_MOST;
    }
    threads
}

#[cfg(test)]
mod tests {
    use super::super::model::Model;
    use super::*;

    fn written(lines: usize) -> Model {
        let rows: String = (0..lines).map(|i| format!("\\n+line {i}")).collect();
        let mut model = Model::default();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#.to_owned(),
            r#"{"k":"call","t":2,"u":"L1/u1","id":"a","do":"edit","path":"a.py"}"#.to_owned(),
            format!(
                r#"{{"k":"done","t":3,"u":"L1/u1","id":"a","do":"edit","ok":true,"diff":"@@ 0 1{rows}"}}"#
            ),
            r#"{"k":"call","t":5,"u":"L1/u1","id":"b","do":"run","cmd":"tests"}"#.to_owned(),
            r#"{"k":"test","t":6,"u":"L1/u1","id":"b","by":"agent","ran":3,"bad":0}"#.to_owned(),
        ] {
            model.take(serde_json::from_str(&event).unwrap());
        }
        model
    }

    fn fold() -> Fold {
        Fold::new([(0., 100.)].into_iter())
    }

    #[test]
    fn what_happens_while_one_watches_is_news_and_a_jump_is_not() {
        let model = written(4);
        let mut band = Band::new(1);
        band.look(&model.works[0], &fold(), 2., 10., true);
        band.look(&model.works[0], &fold(), 4., 11., true);
        assert!(band.moves(11.));
        band.look(&model.works[0], &fold(), 4.5, 20., false);
        assert!(!band.moves(20.));
        band.look(&model.works[0], &fold(), 2., 21., false);
        band.look(&model.works[0], &fold(), 4., 22., false);
        assert!(!band.moves(22.));
    }

    #[test]
    fn a_gain_goes_from_the_old_weight_over_the_new_one_and_rests_there() {
        let model = written(1);
        let mut band = Band::new(1);
        band.look(&model.works[0], &fold(), 4., 10., false);
        band.look(&model.works[0], &fold(), 7., 11., true);
        let weight = |band: &Band, now| band.weight(&band.threads[0], now);
        assert_eq!(weight(&band, 11.), WEIGHT[0]);
        assert!(weight(&band, 11. + GAIN * 0.8) > WEIGHT[1]);
        assert!(!band.moves(12.));
        assert_eq!(weight(&band, 12.), WEIGHT[1]);
    }

    #[test]
    fn near_the_end_of_the_code_the_lens_stays_filled() {
        let model = written(40);
        let mut band = Band::new(1);
        band.look(&model.works[0], &fold(), 4., 10., false);
        band.pose = Pose::Open;
        band.around.goal = 8.;
        assert_eq!((band.filled(0.), band.filled(20.)), (7., 20.));
        let last = band.filled(39.);
        assert!((32. ..35.).contains(&last), "{last}");
    }

    #[test]
    fn the_hand_is_in_the_middle_of_what_was_written_last() {
        let model = written(9);
        let mut band = Band::new(1);
        band.look(&model.works[0], &fold(), 4., 10., false);
        assert_eq!(band.hand(&model.works[0], 4.), 4.);
        band.pose = Pose::Tail(3);
        band.look(&model.works[0], &fold(), 4., 10., false);
        band.lay(10., 1.);
        assert_eq!(band.live.lines.len(), 3);
        let first = band.threads.iter().position(|t| t.id == band.live.lines[0]);
        let row = band.rows[first.unwrap()];
        assert_eq!(row.middle(), band.base_of(0, 1.) - 4.5);
    }
}
