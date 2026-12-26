//! Draws the code of one work left of the line: a string for each line while it is worked on, the
//! strokes of the reviewer through them, and a small picture of the text once it is merged.
use gpui_kit::{Hsla, PathBuilder, point, px};

use super::band::Band;
use super::body::Body;
use super::look::*;
use super::model::{Proof, Work};
use super::motion::{ease, mix};
use super::paint::{Moment, blend};
use super::pen::{Bar, Pen};
use super::source::NEVER;
use super::space::Pose;
use crate::model::Kind;

/// One string, or some neighbours that share one because there is no room for each.
struct Cord {
    top: f32,
    height: f32,
    /// Where each proof begins. A shared string is only as heavy as the weakest of its lines.
    climb: [f64; 5],
    /// Until when it goes, if it does not reach the line.
    died: Option<f64>,
    hot: f32,
    /// The birth of the newest of its lines. Only from then on it is yellow.
    newest: f64,
    source: usize,
    /// How far it has sprung back from the line, 1 for all the way, because its test fails.
    snapped: f32,
    /// The same, in its own colour, because its work ended without a merge.
    loose: f32,
    /// It ends so many pixels before the line, because its piece is taken away.
    back: f32,
}

impl Cord {
    /// How far it has let go of the line.
    fn free(&self) -> f32 {
        self.snapped.max(self.loose)
    }

    fn takes(&self, other: &Self, least: f32) -> bool {
        let near = (self.climb[0] - other.climb[0]).abs() <= GROUP_TIME;
        let alike = self.snapped == other.snapped && self.back == other.back;
        alike && (self.height <= least || near && self.source == other.source)
    }

    fn join(&mut self, other: &Self) {
        self.height += other.height;
        self.hot = self.hot.max(other.hot);
        self.newest = self.newest.max(other.newest);
        self.climb[0] = self.climb[0].min(other.climb[0]);
        for (mine, its) in self.climb.iter_mut().zip(other.climb).skip(1) {
            *mine = mine.max(its);
        }
    }
}

/// Strings below each other that are claims over the same time. They get their gaps together.
#[derive(Clone, Copy)]
struct Claims {
    from: f32,
    to: f32,
    top: f32,
    bottom: f32,
}

pub fn strings(pen: &mut Pen, band: &Band, work: &Work, moment: Moment) {
    let k = pen.scale;
    let below = if moment.slow {
        GROUP_BELOW_SLOW
    } else {
        GROUP_BELOW
    } * k;
    let mut hand = Hand {
        moment,
        shown: band.shown.at * (1. - band.flows.at),
        ends: Ends::new(band, moment, k),
        line: moment.axis.line,
        claims: None,
    };
    if let Some(start) = work.start().filter(|_| band.threads.is_empty()) {
        // Nothing is written yet: so long it has been at it.
        let from = moment.axis.x(moment.fold.drawn(start));
        let middle = band.top.at + (20. * k).min(band.height.at * 0.4);
        let color = pen.look.rule.opacity(band.shown.at * (1. - band.flows.at));
        pen.stroke(
            from.max(MARGIN * k),
            moment.axis.line,
            middle,
            1.2 * k,
            color,
        );
    }
    let mut group: Option<Cord> = None;
    for (thread, row) in band.threads.iter().zip(&band.rows) {
        if row.height < 0.03 {
            continue;
        }
        let age = moment.at - thread.born;
        let one = Cord {
            top: row.top,
            height: row.height,
            climb: thread.climb,
            died: (!thread.stands).then_some(thread.died),
            hot: if thread.stands {
                heat(age, HOT, HOT_ENDS)
            } else {
                0.
            },
            newest: thread.climb[0],
            source: thread.source,
            snapped: if thread.broken {
                band.snapped(thread.id, moment.now)
            } else if thread.falls {
                band.lift.at
            } else {
                0.
            },
            loose: if band.pose == Pose::Ended { 1. } else { 0. },
            back: if thread.out {
                LIFTED * k * band.lift.at
            } else {
                0.
            },
        };
        if row.height >= below {
            if let Some(open) = group.take() {
                hand.draw(pen, &open, ROW_OF_GROUP);
            }
            if thread.letters > 0 {
                hand.draw(pen, &one, ROW_OF_STRING);
            }
            continue;
        }
        if !thread.stands {
            continue;
        }
        if let Some(open) = group.take_if(|g| !g.takes(&one, GROUP_LEAST * k)) {
            hand.draw(pen, &open, ROW_OF_GROUP);
        }
        match &mut group {
            Some(group) => group.join(&one),
            None => group = Some(one),
        }
        if let Some(full) = group.take_if(|g| g.height >= band.group * k) {
            hand.draw(pen, &full, ROW_OF_GROUP);
        }
    }
    if let Some(open) = group {
        hand.draw(pen, &open, ROW_OF_GROUP);
    }
    hand.ends.finish(pen);
    hand.leave_gaps(pen);
}

struct Hand<'a> {
    moment: Moment<'a>,
    shown: f32,
    line: f32,
    ends: Ends,
    claims: Option<Claims>,
}

impl Hand<'_> {
    /// Draws the pieces of a string, one for each proof, from the newest to the oldest.
    fn draw(&mut self, pen: &mut Pen, cord: &Cord, most: f32) {
        let k = pen.scale;
        let axis = self.moment.axis;
        let room = cord.height.min(most * k);
        let middle = cord.top + cord.height / 2.;
        let mut claim = None;
        let mut to = cord.died.map_or(axis.line, |died| axis.x(died)) - cord.back;
        for step in Proof::ALL.into_iter().rev() {
            let i = step as usize;
            if cord.climb[i] == NEVER {
                continue;
            }
            let from = axis.x(cord.climb[i]);
            if to - from < 0.4 {
                continue;
            }
            let mut color = pen.look.string[i];
            let mut thick = room * THICK[i];
            let whole = cord.newest == cord.climb[0];
            if step == Proof::Written && whole {
                color = blend(color, pen.look.hot, cord.hot);
                thick *= 1. + HOT_THICKER * cord.hot;
            }
            if cord.snapped > 0. {
                color = blend(color, pen.look.red, cord.snapped);
            }
            let color = color.opacity(self.shown);
            let thick = thick.max(HAIR);
            let middle = pen.on_pixels(middle, thick);
            let end = self.ends.take(pen, from, to, middle, thick, color, cord);
            if end > from {
                pen.stroke(from, end, middle, thick, color);
            }
            if step == Proof::Tried {
                claim = Some(Claims {
                    from,
                    to,
                    top: middle - thick / 2. - self.ends.reach,
                    bottom: middle + thick / 2. + self.ends.reach,
                });
            }
            to = from;
        }
        if cord.hot > 0. && cord.newest > cord.climb[0] && cord.died.is_none() {
            let color = blend(pen.look.string[0], pen.look.hot, cord.hot).opacity(self.shown);
            let thick = (room * THICK[0] * (1. + HOT_THICKER)).max(HAIR);
            let from = axis.x(cord.newest).min(self.line - 1.);
            let middle = pen.on_pixels(middle, thick);
            let end = self
                .ends
                .take(pen, from, self.line, middle, thick, color, cord);
            if end > from {
                pen.stroke(from, end, middle, thick, color);
            }
        }
        match (self.claims.as_mut(), claim) {
            (Some(block), Some(claim)) if block.from == claim.from && block.to == claim.to => {
                block.bottom = claim.bottom;
            }
            (_, claim) => {
                self.leave_gaps(pen);
                self.claims = claim;
            }
        }
    }

    fn leave_gaps(&mut self, pen: &mut Pen) {
        if let Some(block) = self.claims.take() {
            // Those that tremble have to be there before gaps are cut into them.
            self.ends.finish(pen);
            pen.gaps(block.from, block.to, block.top, block.bottom - block.top);
        }
    }
}

/// How the strings of a work move while its tests run.
pub struct Swing {
    line: f32,
    scale: f32,
    /// How high they tremble, and how far a pull has come and how much of it is left.
    trembles: f32,
    pull: Option<(f32, f32)>,
    now: f32,
}

/// The ends of the strings near the line, where they can tremble and hang. They are curves, which are
/// dear: all that look the same become one path, and only as long as something moves them.
struct Ends {
    swing: Swing,
    /// So far above and below its rest a string can be.
    reach: f32,
    paths: Vec<End>,
}

struct End {
    thick: f32,
    color: Hsla,
    path: PathBuilder,
    points: usize,
}

/// A path with more points would be too dear.
const POINTS: usize = 2000;
/// Between two points of a curve, in pixels.
const PACE: f32 = 6.;

impl Swing {
    pub fn new(band: &Band, line: f32, scale: f32, now: f64) -> Self {
        let pull = band.plucked(now).map(|age| {
            let part = 1. - (1. - age / PLUCK as f32).powi(2);
            let all = line / scale - MARGIN;
            (part * all * 1.05, 1. - part * 0.6)
        });
        Self {
            line,
            scale,
            trembles: band.tremble(now),
            pull,
            // The same wave again after an hour, so that the numbers stay small.
            now: (now % 3600.) as f32,
        }
    }

    /// Where a body stops standing still: nowhere, far before the line, or at its very beginning while
    /// a pull runs back.
    pub fn edge(&self) -> f32 {
        match self.pull {
            Some(_) => f32::NEG_INFINITY,
            None if self.trembles > 0. => self.line - TREMBLE_FAR * self.scale,
            None => f32::INFINITY,
        }
    }

    /// How far a string is from its rest at one place. All swing together, like cloth, are held at the
    /// line and rest further away.
    pub fn at(&self, x: f32) -> f32 {
        let away = (self.line - x) / self.scale;
        let part = (away / TREMBLE_FAR).clamp(0., 1.);
        let held = 6.75 * part * (1. - part).powi(2);
        let beat = away / TREMBLE_WAVE + self.now * TREMBLE_BEATS;
        let swing = self.trembles * held * beat.sin();
        let pull = self.pull.map_or(0., |(far, left)| {
            let near = (away - far) / PLUCK_WIDE;
            PLUCK_HIGH * left * (-near * near).exp()
        });
        (swing - pull) * self.scale
    }
}

impl Ends {
    fn new(band: &Band, moment: Moment, scale: f32) -> Self {
        let swing = Swing::new(band, moment.axis.line, scale, moment.now);
        let pull = if swing.pull.is_some() { PLUCK_HIGH } else { 0. };
        Self {
            reach: 1. + swing.trembles.max(pull) * scale,
            swing,
            paths: Vec::new(),
        }
    }

    /// Draws the soft part of a piece, if there is one, and returns where the straight part ends.
    #[expect(clippy::too_many_arguments, reason = "the parts of one stroke")]
    fn take(
        &mut self,
        pen: &mut Pen,
        from: f32,
        to: f32,
        y: f32,
        thick: f32,
        color: Hsla,
        cord: &Cord,
    ) -> f32 {
        let Swing {
            line,
            scale,
            trembles,
            pull,
            ..
        } = self.swing;
        let soft = trembles > 0. || pull.is_some() || cord.free() > 0.;
        let far = pull.map_or(TREMBLE_FAR, |(far, _)| far + 130.) * scale;
        let edge = line - far;
        if !soft || to <= edge || cord.died.is_some() || cord.back > 0. {
            return to;
        }
        // Each string hangs a little differently, and always in the same way.
        let own = (y * 2.17).rem_euclid(6.);
        let back = cord.free() * SNAP_BACK * scale;
        let (from, to) = (from.max(edge), to.min(line - back));
        if to <= from {
            return from;
        }
        let place = self
            .paths
            .iter()
            .position(|p| p.color == color && (p.thick - thick).abs() < 0.1 && p.points < POINTS);
        let place = place.unwrap_or_else(|| {
            self.paths.push(End {
                thick,
                color,
                path: PathBuilder::stroke(px(thick)),
                points: 0,
            });
            self.paths.len() - 1
        });
        let steps = ((to - from) / (PACE * scale)).ceil().max(1.) as usize;
        for i in 0..=steps {
            let x = mix(from, to, i as f32 / steps as f32);
            let past = (line - x) / scale - SNAP_BACK * cord.free();
            let y = y + self.swing.at(x) + cord.free() * falls(past, own) * scale;
            let at = point(px(x), px(y));
            let end = &mut self.paths[place];
            match i {
                0 => end.path.move_to(at),
                _ => end.path.line_to(at),
            }
        }
        self.paths[place].points += steps + 1;
        if self.paths[place].points >= POINTS {
            self.paths.swap_remove(place).draw(pen);
        }
        from
    }

    fn finish(&mut self, pen: &mut Pen) {
        for end in self.paths.drain(..) {
            end.draw(pen);
        }
    }
}

/// How far a string that has let go falls so far before its end, each a little differently.
pub fn falls(before: f32, own: f32) -> f32 {
    let loose = (1. - before / SNAP_HANGS).clamp(0., 1.);
    (4. + own * 0.8) * loose * loose
}

impl End {
    fn draw(self, pen: &mut Pen) {
        #[cfg(feature = "measure")]
        let _time = super::measure::Watch::start("soft ends");
        let mut path = self.path;
        path.translate(pen.at(0., 0.));
        if let Ok(path) = path.build() {
            pen.window.paint_path(path, self.color);
        }
    }
}

/// The reviewer strikes: the stroke comes from above and stops at the very line that it hits.
pub fn strikes(pen: &mut Pen, band: &Band, body: Option<&Body>, work: &Work, moment: Moment) {
    let k = pen.scale;
    let red = pen
        .look
        .red
        .opacity(band.shown.at * (1. - ease(band.merges.at * 6.)));
    let past = work.hits.partition_point(|h| h.at <= moment.at);
    let found = work.hits[..past]
        .iter()
        .enumerate()
        .filter(|(_, h)| h.is_found());
    for (i, hit) in found {
        let x = moment.axis.x(moment.fold.drawn(hit.at));
        let place = band.threads.iter().position(|t| hit.lines.contains(&t.id));
        let Some(place) = place.filter(|_| x >= (MARGIN - 4.) * k) else {
            continue;
        };
        let (thread, row) = (&band.threads[place], band.rows[place]);
        let top = band.top.at - 2. * k;
        let middle = row.top + (row.height / 2.).min(8. * k);
        let end = body.and_then(|b| b.middle_of(place, x)).unwrap_or(middle);
        let part = band.stroke(i, moment.now);
        let y = mix(top, end, part);
        pen.fill(x - k, top, 2. * k, y - top, red);
        if part > 0.9 {
            pen.cross(x, y, 4.5 * k, red);
        }
        if !thread.stands {
            pen.stroke(x, moment.axis.x(thread.died), end, 2.4 * k, red);
        }
    }
    let ending = work.facts.ending.as_ref();
    if band.pose == Pose::Ended && ending.is_some_and(|e| !e.red.is_empty()) {
        failed_at_github(pen, band, work, moment, red);
    }
}

/// The end itself, when tests failed at GitHub: one stroke where they did.
fn failed_at_github(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, red: Hsla) {
    let k = pen.scale;
    let spans = &work.facts.spans;
    let waited = spans.iter().rfind(|s| s.kind == Kind::Ci);
    let end = waited.and_then(|s| s.end).or(work.facts.ended);
    let x = end.map_or(f32::INFINITY, |end| moment.axis.x(moment.fold.drawn(end)));
    let x = x.min(moment.axis.line - END_BEFORE * k);
    let top = band.top.at - 2. * k;
    let long = band.height.at * END_DEEP;
    pen.fill(x - 1.5 * k, top, 3. * k, long, red);
    pen.cross(x, top + long, 7. * k, red);
}

/// The lines leave their strings one after the other and lie down as the picture of their text.
pub fn picture(
    paint: &mut impl FnMut(Bar),
    look: Look,
    k: f32,
    band: &Band,
    moment: Moment,
    flies: bool,
) {
    let Some(place) = band.picture.filter(|_| band.built > 0.) else {
        return;
    };
    let line = moment.axis.line;
    let long = line - MARGIN * k;
    let standing = band
        .threads
        .iter()
        .zip(&band.rows)
        .filter(|(t, _)| t.stands);
    let count = standing.clone().count().max(1);
    let ended = band.merged.unwrap_or(moment.at);
    let hot = heat(moment.at - ended, HOT_MERGED, HOT_MERGED_ENDS);
    let (left, top, stands) = (band.left.at, band.floor.at, band.stands.at);
    let pitch = GROUND_HEIGHT * k / count as f32;
    let mut shown = band.shown.at;
    // On the way of the river its strings go down themselves, and the picture waits for them.
    let merges = match flies {
        true => band.merges.at,
        false => {
            shown *= ease((band.merges.at - 0.6) / 0.35);
            1.
        }
    };
    if let Some(for_each_line) = place.bar.filter(|_| stands > 0.01) {
        let high = (count as f32 * for_each_line * k).max(2.);
        let right = left + (place.width * 0.78).max(1.);
        let color = look.string[Proof::Checked as usize].opacity(shown * stands);
        let part = ease(band.built);
        paint(Bar {
            from: mix(line - long / 2., left, part),
            to: mix(line, right, part),
            middle: top + high / 2.,
            thick: mix(k, high, part),
            color,
        });
        shown *= 1. - stands;
        if shown < 0.02 {
            return;
        }
    }
    let step = if stands < 0.5 {
        (1.25 * k / pitch).ceil().max(1.) as usize
    } else {
        1
    };
    let column = place.column / 104.;
    let small = (12. + (count as f32).sqrt() * 1.05) * k / 104.;
    for (n, (thread, row)) in standing.enumerate().step_by(step) {
        let part = merges * (1. + MERGE_ROW) - n as f32 / count as f32 * MERGE_ROW;
        let part = ease(part);
        let proof = thread.proof as usize;
        let indent = f32::from(thread.indent.min(90));
        let letters = f32::from(thread.letters).min(96. - indent);
        let letter = mix(small, column, stands);
        let from = left + mix(0., (n / place.rows) as f32 * place.column, stands) + indent * letter;
        let to = from + (letters * letter).max(0.6);
        let y = mix(
            n as f32 * pitch,
            (n % place.rows) as f32 * DAY_ROW * k,
            stands,
        ) + top;
        let thick = mix(
            pitch * step as f32 * 0.8,
            DAY_ROW * k * THICK[proof] * 0.9,
            stands,
        );
        if band.built < 1. {
            // In the film each comes out of the line at the height at which it will stand.
            let part = ease(band.built * 1.5 - n as f32 / count as f32 * 0.5);
            let begin = line - long * (0.25 + 0.6 * ((n * 37 % 97) as f32 / 97.));
            paint(Bar {
                from: mix(begin, from, part),
                to: mix(line, to, part),
                middle: y + thick / 2.,
                thick: mix(0.9 * k, thick, part),
                color: look.string[proof].opacity(shown),
            });
            continue;
        }
        let string = row.height.min(9. * k) * THICK[proof];
        let flies = if part < 1. { 0.9 * ease(part * 3.) } else { 0. };
        let color = blend(look.string[proof], look.hot, hot.max(flies)).opacity(shown);
        paint(Bar {
            from: mix(moment.axis.x(thread.climb[0]), from, part),
            to: mix(line, to, part),
            middle: mix(row.middle(), y + thick / 2., part),
            thick: mix(string, thick, part),
            color,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn string(born: f64, checked: f64) -> Cord {
        Cord {
            top: 0.,
            height: 1.5,
            climb: [born, checked, checked, NEVER, NEVER],
            died: None,
            hot: 0.,
            newest: born,
            source: 0,
            snapped: 0.,
            loose: 0.,
            back: 0.,
        }
    }

    #[test]
    fn a_shared_string_is_as_heavy_as_the_weakest_of_its_lines() {
        let mut shared = string(10., 50.);
        shared.join(&string(20., NEVER));
        assert_eq!(shared.climb, [10., NEVER, NEVER, NEVER, NEVER]);
        assert_eq!(shared.height, 3.);
    }

    #[test]
    fn lines_of_another_file_or_time_get_their_own_string() {
        let first = string(10., 50.);
        assert!(first.takes(&string(100., 50.), GROUP_LEAST));
        assert!(!first.takes(&string(900., 1000.), GROUP_LEAST));
        let other = Cord {
            source: 1,
            ..string(10., 50.)
        };
        assert!(!first.takes(&other, GROUP_LEAST));
        assert!(
            first.takes(&other, 2.),
            "a thread too thin to be seen alone"
        );
    }
}
