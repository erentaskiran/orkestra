//! Heights for the lines of one work. Near the hand of the agent a line is as high as its letters, far
//! from it a hair. The string left of the line of now and the letters right of it share the row.
use super::motion::mix;

/// How a line wants to lie.
#[derive(Clone, Copy, Debug)]
pub struct Wish {
    /// 1 for a line, half for a blank one, less for one that comes or is gone.
    pub weight: f32,
    /// It may have a full row near the hand.
    pub opens: bool,
    /// Room under it for words.
    pub note: f32,
}

#[derive(Clone, Copy, Default, Debug)]
pub struct Row {
    pub top: f32,
    pub height: f32,
    /// So many lines above the opened ones. Negative for all others.
    pub above: f32,
}

impl Row {
    pub fn middle(&self) -> f32 {
        self.top + self.height / 2.
    }
}

pub struct Lens {
    /// The line in the middle, and how many full rows stand at each side of it.
    pub middle: f32,
    pub around: f32,
    /// Over how many lines a full row becomes a hair, above and below.
    pub edges: [f32; 2],
    /// Height of a full row.
    pub row: f32,
    /// 0 is shut: all lines are hairs. 1 is open.
    pub open: f32,
    /// Where the middle lies, and the height of all.
    pub centre: f32,
    pub height: f32,
    /// The highest row of a hair.
    pub loose: f32,
}

#[derive(Default)]
struct Side {
    full: f32,
    hairs: f32,
}

impl Side {
    fn hair(&self, room: f32, loose: f32) -> f32 {
        ((room - self.full) / self.hairs.max(1.)).clamp(0., loose)
    }
}

impl Lens {
    pub fn lay(&self, wishes: &[Wish], rows: &mut Vec<Row>) {
        rows.clear();
        rows.resize(wishes.len(), Row::default());
        if wishes.is_empty() {
            return;
        }
        let middle = self.middle.clamp(0., wishes.len() as f32 - 1.);
        let first = middle as usize;
        let start = middle - first as f32;
        let mut above = self.side(wishes, rows, (0..=first).rev(), start, self.edges[0]);
        let below = first + 1..wishes.len();
        let mut below = self.side(wishes, rows, below, 1. - start, self.edges[1]);
        above.full -= wishes[first].note;
        below.full += wishes[first].note;

        let shut = Side {
            full: above.full + below.full,
            hairs: above.hairs + below.hairs,
        };
        let shut = shut.hair(self.height, self.loose);
        let upper = mix(shut, above.hair(self.centre, self.loose), self.open);
        let lower = mix(
            shut,
            below.hair(self.height - self.centre, self.loose),
            self.open,
        );
        let mut top = (self.centre - above.full - above.hairs * upper).max(0.) * self.open;
        for (i, (row, wish)) in rows.iter_mut().zip(wishes).enumerate() {
            // `side` left the open part in `height`.
            let hair = if i <= first { upper } else { lower };
            let open = row.height;
            row.height = open * self.row + wish.weight * (1. - open) * hair;
            row.top = top;
            top += row.height + wish.note;
            if i > first {
                row.above = -1.;
            }
        }
    }

    fn side(
        &self,
        wishes: &[Wish],
        rows: &mut [Row],
        order: impl Iterator<Item = usize>,
        start: f32,
        edge: f32,
    ) -> Side {
        let mut away = start;
        let mut side = Side::default();
        for i in order {
            let Wish {
                weight,
                opens,
                note,
            } = wishes[i];
            let open = if opens {
                near(away - self.around, edge) * weight * self.open
            } else {
                0.
            };
            rows[i].above = away - self.around;
            rows[i].height = open;
            if opens {
                away += weight;
            }
            side.full += open * self.row + note;
            side.hairs += weight * (1. - open);
        }
        side
    }
}

/// 1 for a full row, 0 for a hair.
fn near(past: f32, edge: f32) -> f32 {
    match past / edge {
        ..=0. => 1.,
        1.0.. => 0.,
        part => 0.5 + 0.5 * (std::f32::consts::PI * part).cos(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lens(middle: f32, open: f32) -> Lens {
        Lens {
            middle,
            around: 8.,
            edges: [1.6, 6.],
            row: 23.,
            open,
            centre: 214.,
            height: 600.,
            loose: 3.4,
        }
    }

    fn rows(lens: &Lens, wishes: &[Wish]) -> Vec<Row> {
        let mut rows = Vec::new();
        lens.lay(wishes, &mut rows);
        rows
    }

    fn standing(count: usize) -> Vec<Wish> {
        let wish = Wish {
            weight: 1.,
            opens: true,
            note: 0.,
        };
        vec![wish; count]
    }

    #[test]
    fn all_lines_have_their_place_without_a_hole() {
        for middle in [8., 300.4, 990.] {
            for open in [0., 0.3, 1.] {
                let rows = rows(&lens(middle, open), &standing(1000));
                for pair in rows.windows(2) {
                    assert!((pair[0].top + pair[0].height - pair[1].top).abs() < 0.01);
                }
                let last = rows.last().unwrap();
                // On its way it may be higher for a moment. The band cuts that off.
                let fits = last.top + last.height < 602. || open == 0.3;
                assert!(rows[0].top >= 0. && fits, "{middle} {open}");
            }
        }
    }

    #[test]
    fn the_middle_is_open_and_the_far_lines_are_hairs() {
        let rows = rows(&lens(500., 1.), &standing(1000));
        assert_eq!(
            (rows[500].height, rows[508].height, rows[492].height),
            (23., 23., 23.)
        );
        assert!(rows[512].height > 4., "it falls slowly below");
        assert!(rows[490].height < 1., "and fast above");
        assert!(rows[516].height < 1.);
        assert!(
            (rows[500].middle() - 214.).abs() < 15.,
            "{}",
            rows[500].middle()
        );
    }

    #[test]
    fn a_shut_lens_treats_all_lines_the_same() {
        let rows = rows(&lens(500., 0.), &standing(1000));
        assert!(rows.iter().all(|r| (r.height - 0.6).abs() < 0.001));
    }

    #[test]
    fn a_note_makes_room_under_its_line() {
        let mut wishes = standing(100);
        wishes[50].note = 32.;
        let rows = rows(&lens(50., 1.), &wishes);
        assert!((rows[51].top - rows[50].top - 23. - 32.).abs() < 0.01);
    }

    #[test]
    fn a_dead_line_stays_a_hair() {
        let mut wishes = standing(100);
        wishes[50] = Wish {
            weight: 0.22,
            opens: false,
            note: 0.,
        };
        let rows = rows(&lens(50., 1.), &wishes);
        assert!(rows[50].height < 0.8);
        assert_eq!(rows[51].height, 23.);
    }

    #[test]
    fn no_lines_no_rows() {
        assert!(rows(&lens(0., 1.), &[]).is_empty());
    }
}
