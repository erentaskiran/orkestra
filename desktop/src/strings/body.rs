//! The code of one work as one body: how many lines lived at a time is how high it is there, and the
//! lines lie in it in the order of the code.
use super::axis::Axis;
use super::band::Thread;
use super::lens::Row;
use super::look::*;
use super::motion::{ease, mix};
use super::source::{LineId, NEVER};

/// One string: neighbours of one file that were written and replaced together, or a part of them. It is
/// only as heavy as the weakest of its lines. Times are on the drawn scale.
#[derive(Clone, Debug)]
pub struct Piece {
    /// Places in the threads of the work.
    lines: Vec<usize>,
    source: usize,
    pub climb: [f64; 5],
    /// The birth of the newest of its lines.
    pub newest: f64,
    pub died: Option<f64>,
    pub broken: bool,
    /// How many lines it stands for.
    mass: f32,
    /// It belongs to a line of code beside the letters.
    at_hand: bool,
    /// Its height at the line, where the lens gives it.
    height: f32,
    /// A gap: it has a place, but nothing to be seen.
    pub hidden: bool,
}

impl Piece {
    fn new(place: usize, thread: &Thread) -> Self {
        Self {
            lines: vec![place],
            source: thread.source,
            climb: thread.climb,
            newest: thread.climb[0],
            died: (!thread.stands).then_some(thread.died),
            broken: thread.broken,
            mass: 1.,
            at_hand: false,
            height: 0.,
            hidden: false,
        }
    }

    fn born(&self) -> f64 {
        self.climb[0]
    }

    fn takes(&self, next: &Self, now: f64) -> bool {
        let near = |a: f64, b: f64| (a - b).abs() <= GROUP_TIME;
        let young = |p: &Self| now - p.born() < HOT_ENDS;
        let ends = match (self.died, next.died) {
            (None, None) => true,
            (Some(a), Some(b)) => near(a, b),
            _ => false,
        };
        let together = self.source == next.source && near(self.born(), next.born());
        !self.at_hand && !next.at_hand && together && ends && young(self) == young(next)
    }

    fn join(&mut self, other: Self) {
        self.lines.extend(other.lines);
        self.mass += other.mass;
        self.height += other.height;
        self.newest = self.newest.max(other.newest);
        self.broken |= other.broken;
        self.climb[0] = self.climb[0].min(other.climb[0]);
        for (mine, its) in self.climb.iter_mut().zip(other.climb).skip(1) {
            *mine = mine.max(its);
        }
    }

    /// The same as so many strings, so that none is much thicker than the others.
    fn split(self, parts: usize) -> impl Iterator<Item = Self> {
        let count = self.lines.len();
        (0..parts).map(move |i| {
            let from = (i * count / parts).min(count - 1);
            let to = ((i + 1) * count / parts).max(from + 1);
            Self {
                lines: self.lines[from..to].to_vec(),
                mass: self.mass / parts as f32,
                ..self.clone()
            }
        })
    }
}

/// The strings of a row that is `height` high. `hand` are the lines of code beside its letters: they come
/// last, because their letters stand at the foot of the row.
pub fn of_row(
    threads: &[Thread],
    hand: &[LineId],
    now: f64,
    height: f32,
    scale: f32,
) -> Vec<Piece> {
    let mut all: Vec<Piece> = Vec::new();
    let mut at_hand: Vec<(usize, Piece)> = Vec::new();
    let mut joins = false;
    for (place, thread) in threads.iter().enumerate() {
        let next = Piece::new(place, thread);
        if let Some(order) = hand.iter().position(|id| *id == thread.id) {
            let next = Piece {
                at_hand: true,
                ..next
            };
            at_hand.push((order, next));
            joins = false;
            continue;
        }
        if thread.letters == 0 {
            continue;
        }
        match all
            .last_mut()
            .filter(|last| joins && last.takes(&next, now))
        {
            Some(last) => last.join(next),
            None => all.push(next),
        }
        joins = true;
    }
    let most = ((height / (STRING_LEAST * scale)) as usize).clamp(1, STRINGS_OF_ROW);
    merge_smallest(&mut all, most);
    let alive = all.iter().filter(|p| p.died.is_none());
    let alive = alive.map(|p| p.mass).sum::<f32>().max(1.);
    let parts = |p: &Piece| {
        let height = p.mass / alive * height;
        ((height / (STRING_USUAL * scale)).round() as usize).clamp(1, most)
    };
    let mut all: Vec<Piece> = all
        .into_iter()
        .flat_map(|p| {
            let parts = parts(&p);
            p.split(parts)
        })
        .collect();
    at_hand.sort_by_key(|(order, _)| *order);
    all.extend(at_hand.into_iter().map(|(_, piece)| piece));
    all
}

/// The smallest goes to that neighbour which is nearer in time, until there are few enough.
fn merge_smallest(all: &mut Vec<Piece>, most: usize) {
    while all.len() > most {
        let smallest = all
            .iter()
            .enumerate()
            .min_by(|a, b| a.1.mass.total_cmp(&b.1.mass));
        let place = smallest.map_or(0, |(place, _)| place);
        let small = all.remove(place);
        let far = |p: &Piece| {
            let other = p.died.is_some() != small.died.is_some();
            (p.born() - small.born()).abs() + if other { 1e5 } else { 0. }
        };
        let above = place.checked_sub(1);
        let below = (place < all.len()).then_some(place);
        let neighbours = above.into_iter().chain(below);
        let near = neighbours.min_by(|a, b| far(&all[*a]).total_cmp(&far(&all[*b])));
        let Some(near) = near.map(|i| &mut all[i]) else {
            return;
        };
        if small.died.is_some() && near.died.is_none() {
            continue;
        }
        if small.mass > near.mass {
            near.died = small.died;
        }
        near.join(small);
    }
}

/// The strings of the work that has the window: near the line each is as high as the lens makes its line.
pub fn of_page(threads: &[Thread], rows: &[Row], scale: f32) -> Vec<Piece> {
    let mut all: Vec<Piece> = Vec::new();
    let mut open = false;
    let mut foot = None;
    let standing = || threads.iter().zip(rows).filter(|(t, _)| t.stands);
    let weight = |thread: &Thread| if thread.letters == 0 { BLANK_ROW } else { 1. };
    let all_mass: f32 = standing().map(|(t, _)| weight(t)).sum();
    let height: f32 = standing().map(|(_, r)| r.height).sum();
    // Left of the lens a string is as high as its lines are many. It stays one of several there.
    let most = all_mass * STRING_USUAL * scale / (BEFORE_LENS * height).max(1.);
    for (place, (thread, row)) in threads.iter().zip(rows).enumerate() {
        if !thread.stands {
            continue;
        }
        let blank = thread.letters == 0;
        let own = row.height >= GROUP_BELOW * scale;
        let next = Piece {
            mass: weight(thread),
            height: row.height,
            hidden: own && blank,
            ..Piece::new(place, thread)
        };
        // Words between two lines, and lines that are gone, keep their place.
        let gap = foot.map_or(0., |foot| row.top - foot);
        if gap > 0.3 {
            all.push(Piece {
                mass: 0.001,
                height: gap,
                hidden: true,
                lines: Vec::new(),
                ..next.clone()
            });
            open = false;
        }
        foot = Some(row.top + row.height);
        let joins = |last: &&mut Piece| {
            let near = (last.born() - next.born()).abs() <= GROUP_TIME;
            open && !own
                && last.source == next.source
                && near
                && last.height <= 4. * scale
                && last.mass < most
        };
        match all.last_mut().filter(joins) {
            Some(last) => last.join(next),
            None => all.push(next),
        }
        open = !own;
    }
    all
}

/// Where a body lies, and how high it is at the line.
#[derive(Clone, Copy)]
pub struct Room {
    pub top: f32,
    pub bottom: f32,
    pub scale: f32,
    /// The lines that live now: they fill the room. Less at an earlier time is lower.
    pub mass: f32,
    /// The height of a line of code beside its letters.
    pub hand: f32,
    /// At the line the strings have the heights of the lens.
    pub lens: bool,
    /// Merged: between these places all strings run together to the width of their way, and end.
    pub run: Option<(f32, f32)>,
}

pub struct Body {
    pub pieces: Vec<Piece>,
    pub room: Room,
    /// The places at which its form is known, from left to right.
    xs: Vec<f32>,
    /// Top and height of every string at each of them.
    form: Vec<(f32, f32)>,
}

impl Body {
    /// `now` is the time at which it ends, at the line or before it.
    pub fn new(pieces: Vec<Piece>, axis: Axis, now: f64, room: Room) -> Option<Self> {
        let k = room.scale;
        let end = axis
            .x(now)
            .min(room.run.map_or(f32::INFINITY, |(_, to)| to));
        let births: Vec<f32> = pieces.iter().map(|p| axis.x(p.born())).collect();
        let deaths: Vec<f32> = pieces
            .iter()
            .map(|p| p.died.map_or(f32::INFINITY, |died| axis.x(died)))
            .collect();
        let first = births.iter().copied().reduce(f32::min)?.max(-20. * k);
        if first >= end {
            return None;
        }
        let mut xs = vec![first, end];
        for event in births.iter().chain(&deaths).filter(|x| **x > -60. * k) {
            xs.extend((0..=6).map(|i| event + OPENS * k * i as f32 / 6.));
        }
        // Where nothing lives the body is gone at once.
        xs.extend(births.iter().map(|x| x - 1.2));
        let closed = deaths.iter().map(|x| x + CLOSES * k);
        xs.extend(closed.flat_map(|x| [x - 0.6, x + 0.1]));
        if let Some((from, to)) = room.run {
            xs.extend((0..=12).map(|i| mix(from, to, i as f32 / 12.)));
        }
        if room.lens {
            xs.extend((0..=14).map(|i| end - (LENS_FROM - 34. * i as f32) * k));
        } else if pieces.iter().any(|p| p.at_hand) {
            xs.extend((0..=10).map(|i| end - (HAND_FROM - 26. * i as f32) * k));
        }
        xs.retain(|x| *x >= first && *x <= end);
        xs.sort_by(f32::total_cmp);
        xs.dedup_by(|b, a| *b - *a < 0.4);
        let mut body = Self {
            pieces,
            room,
            form: Vec::new(),
            xs: Vec::new(),
        };
        let mut form = Vec::with_capacity(xs.len() * body.pieces.len());
        for x in &xs {
            body.cut(*x, end, &births, &deaths, &mut form);
        }
        (body.form, body.xs) = (form, xs);
        Some(body)
    }

    /// The form at one place.
    fn cut(&self, x: f32, end: f32, births: &[f32], deaths: &[f32], form: &mut Vec<(f32, f32)>) {
        let Room {
            top,
            bottom,
            scale: k,
            mass,
            hand,
            lens,
            run,
        } = self.room;
        let between = |from: f32, to: f32| ease((x - from) / (to - from));
        let there = |i: usize| {
            let opens = between(births[i] - 1., births[i] + OPENS * k);
            let closes = match x < deaths[i] {
                true => 0.,
                false => between(deaths[i], deaths[i] + CLOSES * k),
            };
            opens * (1. - closes)
        };
        let high = bottom - top;
        let there: Vec<f32> = (0..self.pieces.len()).map(there).collect();
        let weights = self.pieces.iter().zip(&there);
        let weights: Vec<f32> = weights.map(|(p, there)| p.mass * there).collect();
        let sum: f32 = weights.iter().sum();
        let share = |weight: f32| if sum > 0. { weight / sum } else { 0. };
        let fills = |all: f32| (sum / all.max(0.1)).powf(BODY_BEND).min(1.);
        if lens {
            let all: f32 = self.pieces.iter().map(|p| p.mass).sum();
            let opens = between(end - LENS_FROM * k, end - LENS_TO * k);
            let height = (high * BEFORE_LENS * fills(all)).max(BODY_LEAST * k);
            let mut y = mix((top + bottom - height) / 2., top, opens);
            for ((piece, weight), there) in self.pieces.iter().zip(&weights).zip(&there) {
                let height = mix(share(*weight) * height, piece.height * there, opens);
                form.push((y, height));
                y += height;
            }
            return;
        }
        let opens = between(end - HAND_FROM * k, end - HAND_TO * k);
        let own = |i: usize| match self.pieces[i].at_hand {
            true => hand * opens * there[i],
            false => 0.,
        };
        let at_hand = self.pieces.iter().filter(|p| p.at_hand).count() as f32;
        let height = high * fills(mass + at_hand * 0.6);
        let height = height.max((BODY_LEAST * k).min(high));
        let rest = (height - (0..weights.len()).map(own).sum::<f32>()).max(0.);
        let least = (BODY_LEAST * k / height).min(1.);
        let narrow = run.map_or(1., |(from, to)| mix(1., least, between(from, to)));
        let mut y = (top + bottom - height * narrow) / 2.;
        for (i, weight) in weights.iter().enumerate() {
            let height = (share(*weight) * rest + own(i)) * narrow;
            form.push((y, height));
            y += height;
        }
    }

    pub fn left(&self) -> f32 {
        self.xs[0]
    }

    pub fn end(&self) -> f32 {
        self.xs[self.xs.len() - 1]
    }

    /// Top and height of a string.
    pub fn at(&self, piece: usize, x: f32) -> (f32, f32) {
        let right = self.xs.partition_point(|known| *known <= x);
        let right = right.clamp(1, self.xs.len() - 1);
        let left = right - 1;
        let (from, to) = (self.xs[left], self.xs[right]);
        let part = ((x - from) / (to - from)).clamp(0., 1.);
        let form = |column: usize| self.form[column * self.pieces.len() + piece];
        let (a, b) = (form(left), form(right));
        (mix(a.0, b.0, part), mix(a.1, b.1, part))
    }

    /// The places between two others at which a string can bend.
    pub fn bends(&self, from: f32, to: f32) -> &[f32] {
        let first = self.xs.partition_point(|x| *x <= from);
        let last = self.xs.partition_point(|x| *x < to);
        &self.xs[first..last.max(first)]
    }

    /// The upper and the lower edge of all strings together.
    pub fn edges(&self) -> impl DoubleEndedIterator<Item = (f32, f32, f32)> {
        let count = self.pieces.len();
        let columns = self.xs.iter().zip(self.form.chunks(count));
        columns.map(|(x, column)| {
            let last = column[column.len() - 1];
            (*x, column[0].0, last.0 + last.1)
        })
    }

    /// The middle of the string in which a line lies.
    pub fn middle_of(&self, line: usize, x: f32) -> Option<f32> {
        let piece = self.pieces.iter().position(|p| p.lines.contains(&line))?;
        let (top, height) = self.at(piece, x);
        Some(top + height / 2.)
    }

    /// The parts of a string from left to right, each with its proof: a proof goes on until the next.
    pub fn parts(&self, piece: usize, now: f64) -> impl Iterator<Item = (usize, f64, f64)> {
        let climb = self.pieces[piece].climb;
        let past = move |step: usize| climb[step] <= now && climb[step] != NEVER;
        (0..climb.len()).filter(move |s| past(*s)).map(move |step| {
            let next = climb[step + 1..].iter().copied().fold(now, f64::min);
            (step, climb[step], next.max(climb[step]))
        })
    }
}

#[cfg(test)]
pub fn thread(id: LineId, born: f64) -> Thread {
    Thread {
        id,
        source: 0,
        stands: true,
        broken: false,
        held: false,
        out: false,
        falls: false,
        proof: super::model::Proof::Written,
        born,
        few: false,
        climb: [born, NEVER, NEVER, NEVER, NEVER],
        died: NEVER,
        indent: 0,
        letters: 9,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn room(mass: f32) -> Room {
        Room {
            top: 100.,
            bottom: 200.,
            scale: 1.,
            mass,
            hand: 22.,
            lens: false,
            run: None,
        }
    }

    fn axis() -> Axis {
        Axis::new(1000., 40., 10_000., 9000., 1000.)
    }

    #[test]
    fn a_row_has_only_as_many_strings_as_can_be_seen() {
        let threads: Vec<Thread> = (0..400)
            .map(|i| thread(i, f64::from(i % 50) * 200.))
            .collect();
        let count = |height| of_row(&threads, &[], 10_000., height, 1.).len();
        assert_eq!((count(100.), count(14.)), (20, 3));
        let few = [thread(1, 0.), thread(2, 0.)];
        let few = of_row(&few, &[], 10_000., 100., 1.);
        assert!(few.len() > 10, "a large one is drawn as several");
    }

    #[test]
    fn a_shared_string_is_as_heavy_as_the_weakest_of_its_lines() {
        let mut checked = thread(1, 10.);
        checked.climb = [10., 20., 30., NEVER, NEVER];
        let mut tried = thread(2, 12.);
        tried.climb = [12., 40., NEVER, NEVER, NEVER];
        let all = of_row(&[checked, tried], &[], 10_000., 5., 1.);
        assert_eq!(all[0].climb, [10., 40., NEVER, NEVER, NEVER]);
        let body = Body::new(all, axis(), 10_000., room(2.)).unwrap();
        let parts: Vec<_> = body.parts(0, 10_000.).collect();
        assert_eq!(parts, [(0, 10., 40.), (1, 40., 10_000.)]);
    }

    #[test]
    fn the_body_grows_with_its_lines_and_fills_its_row_at_the_line() {
        let early = (0..10).map(|i| thread(i, 3000.));
        let late = (10..40).map(|i| thread(i, 8000.));
        let threads: Vec<Thread> = early.chain(late).collect();
        let all = of_row(&threads, &[39], 10_000., 78., 1.);
        let body = Body::new(all, axis(), 10_000., room(39.)).unwrap();
        let high = |edge: (f32, f32, f32)| edge.2 - edge.1;
        let heights: Vec<f32> = body.edges().map(high).collect();
        assert!(heights.windows(2).all(|h| h[1] >= h[0] - 0.01));
        assert!(heights[heights.len() - 1] > 99.);
        let hand = body.at(body.pieces.len() - 1, 1000.);
        assert!(hand.1 > 22. && hand.1 < 26., "{hand:?}");
        assert!((hand.0 + hand.1 - 200.).abs() < 0.6);
    }

    #[test]
    fn a_merged_body_runs_together_over_its_last_part() {
        let threads: Vec<Thread> = (0..40).map(|i| thread(i, 3000.)).collect();
        let all = of_row(&threads, &[], 10_000., 78., 1.);
        let merged = Room {
            run: Some((800., 880.)),
            ..room(40.)
        };
        let body = Body::new(all, axis(), 10_000., merged).unwrap();
        let high = |x: f32| {
            let at = |piece| body.at(piece, x);
            let last = at(body.pieces.len() - 1);
            last.0 + last.1 - at(0).0
        };
        assert_eq!(body.end(), 880.);
        assert!((high(800.) - 100.).abs() < 0.1);
        assert!((high(880.) - BODY_LEAST).abs() < 0.1);
    }

    #[test]
    fn a_body_that_would_end_before_it_begins_is_none() {
        let threads = [thread(1, 9990.)];
        let all = of_row(&threads, &[], 10_000., 78., 1.);
        let merged = Room {
            run: Some((700., 760.)),
            ..room(1.)
        };
        assert!(Body::new(all, axis(), 10_000., merged).is_none());
    }

    #[test]
    fn far_lines_of_a_page_stay_several_strings() {
        let threads: Vec<Thread> = (0..300).map(|i| thread(i, 3000.)).collect();
        let row = |i: usize| Row {
            top: 100. + i as f32,
            height: 1.,
            above: 0.,
        };
        let rows: Vec<Row> = (0..300).map(row).collect();
        let pieces = of_page(&threads, &rows, 1.);
        assert!(pieces.len() > 30, "{}", pieces.len());
    }

    #[test]
    fn on_a_page_strings_and_letters_have_one_height() {
        let threads: Vec<Thread> = (0..3).map(|i| thread(i, 3000.)).collect();
        let row = |top, height| Row {
            top,
            height,
            above: 0.,
        };
        let rows = [row(100., 1.), row(101., 24.), row(140., 24.)];
        let all = of_page(&threads, &rows, 1.);
        let room = Room {
            bottom: 164.,
            lens: true,
            ..room(3.)
        };
        let body = Body::new(all, axis(), 10_000., room).unwrap();
        assert_eq!(body.middle_of(1, 1000.), Some(113.));
        assert_eq!(body.middle_of(2, 1000.), Some(152.), "after the words");
    }
}
