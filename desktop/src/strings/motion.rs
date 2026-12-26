//! A number on its way. It keeps its speed when its goal changes, so any move can be interrupted.

/// The part of the way on which old words go out: about 80 ms of a usual spring.
const WORDS_GONE: f32 = 0.22;

/// Critically damped: it never swings over.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Spring {
    pub at: f32,
    speed: f32,
    pub goal: f32,
}

impl Spring {
    pub fn new(at: f32) -> Self {
        Self {
            at,
            speed: 0.,
            goal: at,
        }
    }

    pub fn jump(&mut self, to: f32) {
        *self = Self::new(to);
    }

    /// Goes on for `seconds`. `None` for no motion: then it is there at once.
    pub fn step(&mut self, seconds: Option<f32>, rate: f32) {
        let Some(seconds) = seconds else {
            return self.jump(self.goal);
        };
        let away = self.at - self.goal;
        let fade = (-rate * seconds).exp();
        let push = (self.speed + rate * away) * seconds;
        self.at = self.goal + (away + push) * fade;
        self.speed = (self.speed - rate * push) * fade;
        let near = 5e-4 * (1. + self.goal.abs());
        if (self.at - self.goal).abs() < near && self.speed.abs() < near * rate {
            self.jump(self.goal);
        }
    }

    /// How much one sees of the words of a scene that comes with this spring from 0 to 1. Those of the
    /// old scene are gone before those of the new one begin.
    pub fn words(&self) -> f32 {
        match self.goal > 0.5 {
            true => ease((self.at - WORDS_GONE) / 0.6),
            false => ease((self.at - 1. + WORDS_GONE) / WORDS_GONE),
        }
    }

    /// The same for the words that stand there while the spring is at 0.
    pub fn words_without(&self) -> f32 {
        let flipped = Self {
            at: 1. - self.at,
            goal: 1. - self.goal,
            ..*self
        };
        flipped.words()
    }

    pub fn speed(&self) -> f32 {
        self.speed
    }

    pub fn moves(&self) -> bool {
        self.at != self.goal || self.speed != 0.
    }
}

/// 0 to 1 with soft ends.
pub fn ease(x: f32) -> f32 {
    let x = x.clamp(0., 1.);
    x * x * (3. - 2. * x)
}

pub fn mix(from: f32, to: f32, part: f32) -> f32 {
    from + (to - from) * part
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_arrives_without_swinging_over_and_then_rests() {
        let mut spring = Spring::new(0.);
        spring.goal = 100.;
        for _ in 0..240 {
            spring.step(Some(1. / 120.), 11.);
            assert!(spring.at <= 100.);
        }
        assert!(!spring.moves());
        assert_eq!(spring.at, 100.);
    }

    #[test]
    fn a_new_goal_does_not_stop_it() {
        let mut spring = Spring::new(0.);
        spring.goal = 100.;
        for _ in 0..12 {
            spring.step(Some(1. / 120.), 11.);
        }
        let before = spring.at;
        spring.goal = 0.;
        spring.step(Some(1. / 120.), 11.);
        assert!(spring.at > before, "it goes on a little before it turns");
    }

    #[test]
    fn the_way_does_not_depend_on_the_frames() {
        let run = |frames: usize| {
            let mut spring = Spring::new(0.);
            spring.goal = 100.;
            for _ in 0..frames {
                spring.step(Some(0.2 / frames as f32), 11.);
            }
            spring.at
        };
        assert!((run(2) - run(48)).abs() < 0.01);
    }

    #[test]
    fn old_words_are_gone_before_new_ones_begin() {
        for (from, to) in [(0., 1.), (1., 0.)] {
            let mut spring = Spring::new(from);
            assert_eq!((spring.words(), spring.words_without()), (from, to));
            spring.goal = to;
            for _ in 0..200 {
                spring.step(Some(1. / 120.), 11.);
                assert!(spring.words() == 0. || spring.words_without() == 0.);
            }
            assert_eq!((spring.words(), spring.words_without()), (to, from));
        }
    }

    #[test]
    fn without_motion_it_is_there_at_once() {
        let mut spring = Spring::new(0.);
        spring.goal = 7.;
        spring.step(None, 11.);
        assert_eq!((spring.at, spring.moves()), (7., false));
    }
}
