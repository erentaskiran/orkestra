//! The line of now as one path: it goes round exactly what is let in, and with the brake it gets teeth.
use super::pen::Pen;

/// A place where the line leaves its way: right of it around what it lets in, or left of it back to
/// where a step began.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Turn {
    pub top: f32,
    pub height: f32,
    /// Less than nothing for a turn to the left.
    pub width: f32,
}

/// Straight pieces with square corners, each from its left upper corner, with its size.
fn pieces(x: f32, top: f32, bottom: f32, thick: f32, turns: &[Turn]) -> Vec<[f32; 4]> {
    let half = thick / 2.;
    let mut turns: Vec<Turn> = turns.to_vec();
    turns.retain(|t| t.width.abs() >= thick && t.height > 2. * thick);
    turns.sort_by(|a, b| a.top.total_cmp(&b.top));
    let mut all = Vec::new();
    let mut down = top;
    for turn in turns {
        let (upper, lower) = (turn.top.max(down), (turn.top + turn.height).min(bottom));
        if lower - upper < 2. * thick {
            continue;
        }
        all.push([x - half, down, thick, upper + thick - down]);
        let far = x + turn.width;
        let (left, right) = (x.min(far), x.max(far));
        let across = right - left + thick;
        all.push([left - half, upper, across, thick]);
        all.push([far - half, upper, thick, lower - upper]);
        all.push([left - half, lower - thick, across, thick]);
        down = lower - thick;
    }
    all.push([x - half, down, thick, bottom - down]);
    all
}

impl Pen<'_> {
    /// In the past it has gaps, and no turns.
    pub fn line(&mut self, x: f32, top: f32, bottom: f32, turns: &[Turn], past: bool) {
        let k = self.scale;
        let dots = self.window.scale_factor();
        let thick = (2.4 * k * dots).round().max(2.) / dots;
        let ink = self.look.ink;
        if past {
            let mut y = top;
            while y < bottom {
                let height = (7. * k).min(bottom - y);
                self.fill(x - thick / 2., y, thick, height, ink);
                y += 12. * k;
            }
            return;
        }
        for [x, y, width, height] in pieces(x, top, bottom, thick, turns) {
            self.fill(x, y, width, height, ink);
        }
    }

    /// Beside a work that gives no sign the line is only points.
    pub fn line_waits(&mut self, x: f32, top: f32, height: f32) {
        let k = self.scale;
        let mut y = top + 3. * k;
        while y < top + height {
            let gap = (9. * k).min(top + height - y);
            self.fill(x - 3. * k, y, 6. * k, gap, self.look.ground);
            y += 12. * k;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_is_one_path_around_a_thing() {
        let turn = Turn {
            top: 40.,
            height: 25.,
            width: 300.,
        };
        let all = pieces(100., 0., 200., 2., &[turn]);
        assert_eq!(
            all,
            [
                [99., 0., 2., 42.],
                [99., 40., 302., 2.],
                [399., 40., 2., 25.],
                [99., 63., 302., 2.],
                [99., 63., 2., 137.],
            ]
        );
    }

    #[test]
    fn a_tooth_goes_to_the_left_and_a_small_one_is_none() {
        let turn = |top, width| Turn {
            top,
            height: 30.,
            width,
        };
        let all = pieces(100., 0., 200., 2., &[turn(80., -40.), turn(20., 0.5)]);
        assert_eq!(all.len(), 5);
        assert_eq!(all[2], [59., 80., 2., 30.]);
        assert!(all.iter().all(|p| p[2] > 0. && p[3] > 0.));
    }
}
