//! Where a time lies in the window. One scale from eight hours to one edit: the nearer to the line,
//! the wider, and hours in which nothing worked take no room.
use std::hash::{DefaultHasher, Hash, Hasher};

use super::look::{FOLDED, IDLE};
use super::model::Time;

/// Time without its idle parts. Between the knots it runs evenly.
#[derive(Default, PartialEq)]
pub struct Fold {
    knots: Vec<(Time, f64)>,
}

impl Fold {
    /// `busy` are the times in which something worked, in any order.
    pub fn new(busy: impl Iterator<Item = (Time, Time)>) -> Self {
        let mut busy: Vec<_> = busy.collect();
        busy.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut knots = Vec::new();
        let mut end = match busy.first() {
            Some(first) => first.0,
            None => return Self::default(),
        };
        let mut drawn = 0.;
        let mut since = end;
        knots.push((end, 0.));
        for (from, to) in busy {
            if from - end > IDLE {
                drawn += end - since;
                knots.push((end, drawn));
                drawn += FOLDED;
                knots.push((from, drawn));
                since = from;
            }
            end = end.max(to);
        }
        Self { knots }
    }

    /// Two scales with the same mark draw every time at the same place.
    pub fn mark(&self) -> u64 {
        let mut all = DefaultHasher::new();
        for (time, drawn) in &self.knots {
            (time.to_bits(), drawn.to_bits()).hash(&mut all);
        }
        all.finish()
    }

    /// Seconds on the drawn scale. Before the first and after the last knot time is not folded.
    pub fn drawn(&self, at: Time) -> f64 {
        let next = self.knots.partition_point(|k| k.0 <= at);
        let Some(&(time, drawn)) = self.knots.get(next.saturating_sub(1)) else {
            return at;
        };
        match self.knots.get(next) {
            Some(&(later, further)) if next > 0 && further - drawn < later - time => {
                drawn + (at - time) / (later - time) * (further - drawn)
            }
            _ => drawn + at - time,
        }
    }

    pub fn time(&self, drawn: f64) -> Time {
        let next = self.knots.partition_point(|k| k.1 <= drawn);
        let Some(&(time, before)) = self.knots.get(next.saturating_sub(1)) else {
            return drawn;
        };
        match self.knots.get(next) {
            Some(&(later, further)) if next > 0 && further - before < later - time => {
                time + (drawn - before) / (further - before) * (later - time)
            }
            _ => time + drawn - before,
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub struct Axis {
    /// The place of the line, and the time that stands on it, on the drawn scale.
    pub line: f32,
    now: f64,
    /// So much of the time in sight runs evenly.
    knee: f32,
    /// Pixels for each step of the logarithm.
    pace: f32,
}

impl Axis {
    /// `depth` is how much time lies between `left` and the line.
    pub fn new(line: f32, left: f32, now: f64, depth: f32, knee: f32) -> Self {
        Self {
            line,
            now,
            knee,
            pace: (line - left).max(1.) / (depth / knee).ln_1p(),
        }
    }

    /// The same window for a work that has stood still for so many seconds: its strings run on to the
    /// line.
    pub fn back(self, seconds: f32) -> Self {
        Self {
            now: self.now - f64::from(seconds),
            ..self
        }
    }

    /// The same, but it only goes on when something of it would move by a tenth of a pixel. At other
    /// times nothing has to be drawn again.
    pub fn in_steps(self) -> Self {
        let finest = 0.1 / self.pace;
        let knee = ((self.knee.ln() / finest).floor() * finest).exp();
        let step = f64::from(finest * knee);
        Self {
            now: (self.now / step).floor() * step,
            knee,
            ..self
        }
    }

    /// All that it is made of.
    pub fn numbers(&self) -> [f32; 5] {
        let whole = self.now.floor();
        let rest = (self.now - whole) as f32;
        [self.line, whole as f32, rest, self.knee, self.pace]
    }

    /// The place of a drawn time; the line itself for everything after it.
    pub fn x(&self, drawn: f64) -> f32 {
        let ago = ((self.now - drawn) as f32).max(0.) / self.knee;
        self.line - self.pace * ago.ln_1p()
    }

    pub fn drawn(&self, x: f32) -> f64 {
        let ago = self.knee * ((self.line - x) / self.pace).exp_m1();
        self.now - f64::from(ago)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HOUR: f64 = 3600.;

    fn axis(depth: f32) -> Axis {
        Axis::new(960., 40., 10. * HOUR, depth, depth / 16.)
    }

    #[test]
    fn idle_hours_are_folded_and_come_back_the_same() {
        let fold =
            Fold::new([(9. * HOUR, 10. * HOUR), (0., HOUR), (0.5 * HOUR, 2. * HOUR)].into_iter());
        assert_eq!(fold.drawn(2. * HOUR), 2. * HOUR);
        assert_eq!(fold.drawn(9. * HOUR), 2. * HOUR + FOLDED);
        assert_eq!(fold.drawn(11. * HOUR), 4. * HOUR + FOLDED);
        for minute in -30..700 {
            let at = f64::from(minute) * 60.;
            assert!((fold.time(fold.drawn(at)) - at).abs() < 1e-3, "{minute}");
        }
    }

    #[test]
    fn time_never_runs_backwards_on_the_axis() {
        let fold = Fold::new([(0., HOUR), (5. * HOUR, 6. * HOUR)].into_iter());
        let drawn: Vec<f64> = (0..400).map(|m| fold.drawn(f64::from(m) * 60.)).collect();
        assert!(drawn.windows(2).all(|w| w[0] < w[1]));
    }

    #[test]
    fn the_depth_ends_at_the_left_edge() {
        for depth in [8. * 3600., 60., 6.] {
            let axis = axis(depth);
            assert_eq!(axis.x(axis.now), 960.);
            assert!((axis.x(axis.now - f64::from(depth)) - 40.).abs() < 0.1);
            assert!((axis.x(axis.drawn(300.)) - 300.).abs() < 0.1);
            assert_eq!(axis.x(axis.now + 5.), 960.);
        }
    }

    #[test]
    fn in_steps_nothing_is_further_than_a_part_of_a_pixel() {
        let axis = Axis::new(960., 40., 10. * HOUR + 0.123, 7000., 777.7);
        let steps = axis.in_steps();
        for ago in [0., 5., 60., 600., 7000.] {
            let (x, near) = (axis.x(axis.now - ago), steps.x(axis.now - ago));
            assert!((x - near).abs() < 0.25, "{ago}: {x} {near}");
        }
        let frame = |i: i32| {
            let gone = f64::from(i) / 120.;
            let depth = 7000. + gone as f32;
            Axis::new(960., 40., 10. * HOUR + gone, depth, depth / 9.).in_steps()
        };
        let all: Vec<Axis> = (0..120).map(frame).collect();
        let changes = all.windows(2).filter(|w| w[0] != w[1]).count();
        assert!((1..=12).contains(&changes), "{changes} in a second");
    }

    #[test]
    fn nothing_worked_yet() {
        assert_eq!(Fold::new([].into_iter()).drawn(5.), 5.);
    }
}
