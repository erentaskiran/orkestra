//! Where every work wants to be. Springs lead there from any other place, so there are no pages:
//! a thin row becomes the opened work, and a merged one lies down on the ground or stands up.
use super::ask::AskId;
use super::look::*;
use super::row::{first_line, line_of_row};

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum View {
    All,
    One(u32),
    /// All that one work changed.
    Change(u32),
    /// What was merged, side by side.
    Day,
    /// What each of the last days has cost.
    Weeks,
    /// A page about ork itself, or the way to the first work.
    Page,
}

pub struct Guest {
    pub id: u32,
    pub asks: bool,
    /// It has not begun yet.
    pub queued: bool,
    pub merged: bool,
    /// It has ended without a merge.
    pub failed: bool,
    /// Its living lines, for the picture of a merged one.
    pub lines: usize,
    /// Where its way comes to `main`: the middle of its small picture.
    pub ended: f32,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Pose {
    /// Title and verb, and its strings.
    Thin,
    /// The same, with so many lines of code from the hand of its agent.
    Tail(u8),
    /// It waits for its start, so it has only words.
    Queued,
    /// The work is over, and its row waits for the next one.
    Over,
    /// The one that the user has opened.
    Open,
    /// It has the window for itself.
    Alone,
    /// The same, and it is merged.
    Finished,
    /// The same, and it has ended without a merge: words in the place of the code.
    Ended,
    /// Its question lies right of the line, so it has only strings.
    Paper,
}

impl Pose {
    pub fn is_open(self) -> bool {
        !matches!(
            self,
            Self::Thin | Self::Tail(_) | Self::Queued | Self::Over | Self::Paper
        )
    }

    pub fn has_code(self) -> bool {
        self.is_open() && self != Self::Ended
    }

    /// A row that nobody has opened: as many lines of code as have room under its words.
    fn of(height: f32, scale: f32) -> Self {
        let room = height - first_line(scale) - 20. * scale;
        match (room / line_of_row(scale)).floor() + 1. {
            lines if lines >= 1. => Self::Tail(lines.min(LINES_OF_ROW as f32) as u8),
            _ => Self::Thin,
        }
    }

    /// Its strings are a part of the river.
    pub fn flows(self) -> bool {
        !matches!(
            self,
            Self::Paper | Self::Queued | Self::Finished | Self::Ended
        )
    }

    pub fn is_over(self) -> bool {
        matches!(self, Self::Finished | Self::Ended)
    }

    pub fn is_alone(self) -> bool {
        matches!(self, Self::Alone | Self::Finished | Self::Ended)
    }
}

impl Guest {
    fn is_over(&self) -> bool {
        self.merged || self.failed
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Spot {
    /// A row at the line, from top to bottom.
    Row { top: f32, height: f32, pose: Pose },
    /// The code as bars, one for each line.
    Picture(Picture),
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Picture {
    pub left: f32,
    pub top: f32,
    pub width: f32,
    /// It stands in the day. Else it lies on the ground.
    pub stands: bool,
    /// Lines in one column of a standing one, and the width of the column.
    pub rows: usize,
    pub column: f32,
    /// Of very many each is only a bar. So high is that for each of its lines.
    pub bar: Option<f32>,
    /// False for one that has no room left.
    pub fits: bool,
}

/// A question that lies behind the line.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Paper {
    pub ask: AskId,
    pub open: bool,
    /// The height that its words need, or most of what it can get while nobody knows.
    pub need: Option<f32>,
}

/// Everything that decides about the places.
pub struct Room<'a> {
    pub width: f32,
    pub height: f32,
    pub view: View,
    /// The merged ones from the oldest on.
    pub guests: &'a [Guest],
    /// The works that have a row, from top to bottom. Those that ask leave it.
    pub rows: &'a [u32],
    /// How many works ork lets run at once.
    pub places: usize,
    /// From top to bottom.
    pub papers: &'a [Paper],
    /// The row under the hand of the user.
    pub chosen: Option<u32>,
    /// The first row in sight of a list that has more than fit.
    pub first: usize,
    /// The words that were found stand in the place of the rows.
    pub finds: bool,
    /// The line gives way, because nothing new is to start.
    pub shut: bool,
    /// Something is to be repaired, and says so above all.
    pub trouble: bool,
    /// The field for new work stands above the rows, and is so high.
    pub new_work: Option<f32>,
}

#[derive(Default)]
pub struct Plan {
    /// The factor for all sizes of `look`.
    pub scale: f32,
    pub line: f32,
    pub top: f32,
    pub bottom: f32,
    pub spots: Vec<(u32, Spot)>,
    /// Top and height of every paper.
    pub papers: Vec<(Paper, f32, f32)>,
    /// Top and height of the paper that says what is to be repaired.
    pub trouble: Option<(f32, f32)>,
    /// Where the field for new work begins.
    pub new_work: Option<f32>,
    /// The most that an open paper can get.
    pub paper_most: f32,
    /// The same for one whose words need more: the works below it shrink to a few lines.
    pub most_of_words: f32,
    /// The first row in sight, and how many are above and below.
    pub first: usize,
    pub above: usize,
    pub below: usize,
    /// Top and height of a place that no work has.
    pub free: Option<(f32, f32)>,
    /// Works that run beside the opened one and have no room.
    pub unseen: usize,
}

pub fn scale(width: f32, height: f32) -> f32 {
    (width / 1920.).min(height / 1080.).clamp(0.7, 1.34)
}

pub fn plan(room: &Room) -> Plan {
    let Room {
        width,
        height,
        view,
        guests,
        papers,
        ..
    } = *room;
    let k = scale(width, height);
    let chosen = match view {
        View::One(id) | View::Change(id) => guests.iter().find(|g| g.id == id),
        _ => None,
    };
    let over = chosen.filter(|g| g.merged || g.failed);
    let part = match view {
        View::Day if !papers.is_empty() => LINE_OF_DAY_WITH_QUESTION,
        View::Day => LINE_OF_DAY,
        View::Weeks => LINE_OF_WEEKS,
        View::Page => LINE_OF_PAGE,
        _ if room.finds => LINE_OF_FIND,
        View::Change(_) => LINE_OF_FINISHED,
        _ if over.is_some() => LINE_OF_FINISHED,
        View::One(_) => LINE_OF_ONE,
        View::All if !papers.is_empty() || room.trouble => LINE_WITH_QUESTION,
        View::All => LINE,
    };
    let shut = if room.shut { SHUT * k } else { 0. };
    let mut plan = Plan {
        scale: k,
        line: (width * part - shut).round(),
        top: TOP * k,
        bottom: height - BOTTOM * k,
        ..Plan::default()
    };
    let merged: Vec<&Guest> = guests.iter().filter(|g| g.merged).collect();
    let find = |id: &u32| guests.iter().find(|g| g.id == *id);
    let rows: Vec<&Guest> = room.rows.iter().filter_map(find).collect();
    let rows: Vec<&Guest> = rows.into_iter().filter(|g| !g.asks).collect();
    let no_rows = room.finds || matches!(view, View::Change(_) | View::Weeks | View::Page);
    let no_papers = no_rows || over.is_some();
    let papers = if no_papers { &[] } else { papers };
    let share = match view {
        View::Day => (PAPER_OF_DAY, 1.),
        View::One(_) => (PAPER_OF_ONE, WORDS_OF_ONE),
        _ if rows.len() > 8 => (PAPER_OF_MANY, 1.),
        _ => (PAPER, 1.),
    };
    let mut first = plan.top + ABOVE_ROWS * k;
    if room.trouble {
        let height = (TROUBLE * k).max(TROUBLE_LEAST);
        plan.trouble = Some((first, height));
        first += height + 14. * k;
    }
    if let Some(field) = room.new_work {
        plan.new_work = Some(first);
        first += field + NEW_WORK * k;
    }
    let after = plan.papers(papers, share, first);
    if view == View::Day {
        plan.day(&merged, width);
        return plan;
    }
    if no_rows {
        return plan;
    }
    if let Some(work) = over {
        let first = plan.top + ABOVE_ROWS * k;
        let pose = if work.merged {
            Pose::Finished
        } else {
            Pose::Ended
        };
        plan.row(work.id, first, plan.bottom - first + 6. * k, pose);
        return plan;
    }
    match chosen {
        Some(work) => plan.one(work.id, &rows, after),
        None => plan.rows(&rows, after, room),
    }
    // The strings of a work that asks stand at the height of its paper.
    for (paper, top, height) in plan.papers.clone() {
        let id = paper.ask.work;
        if !plan.spots.iter().any(|s| s.0 == id) {
            plan.row(id, top, height - 8. * k, Pose::Paper);
        }
    }
    plan.ground(&merged);
    plan
}

impl Plan {
    fn row(&mut self, id: u32, top: f32, height: f32, pose: Pose) {
        self.spots.push((id, Spot::Row { top, height, pose }));
    }

    /// Lays the papers and returns where the rows begin.
    fn papers(
        &mut self,
        papers: &[Paper],
        (share, share_of_words): (f32, f32),
        mut top: f32,
    ) -> f32 {
        let k = self.scale;
        let strip = (STRIP * k).max(STRIP_LEAST);
        // Some rows stay in sight, however many questions wait.
        let others = papers.len().saturating_sub(1) as f32 * (strip + 2. * k);
        let rows = 3. * (ROW_LOWEST * k).max(ROW_LEAST) + 24. * k;
        let room = self.bottom - top;
        self.most_of_words = ((room - others) * share_of_words).min(room - others - rows);
        self.paper_most = (room * share).min(self.most_of_words);
        for paper in papers {
            let height = match paper.open {
                true => paper
                    .need
                    .unwrap_or(self.paper_most * 0.8)
                    .min(self.most_of_words),
                false => strip,
            };
            self.papers.push((*paper, top, height));
            top += height + 2. * k;
        }
        if !papers.is_empty() {
            top += 14. * k;
        }
        top
    }

    /// One work has the window, and the others stand below it when they are few.
    fn one(&mut self, id: u32, rows: &[&Guest], top: f32) {
        let k = self.scale;
        let others: Vec<&&Guest> = rows
            .iter()
            .filter(|w| w.id != id && !w.is_over() && !w.queued)
            .collect();
        let thin = (THIN_BY_ONE * k).max(ROW_LEAST);
        let all = self.bottom - self.top - ABOVE_ROWS * k;
        let high = others.len() as f32 * thin;
        let rest = self.bottom - top - high;
        let fit = others.len() <= 8 && high < all * 0.3 && rest > (330. * k).max(300.);
        let (below, gap) = match fit && !others.is_empty() {
            true => (others.len() as f32 * thin, 14. * k),
            false => (0., 26. * k),
        };
        let height = (self.bottom - top - below - gap).max(120. * k);
        self.row(id, top, height, Pose::Alone);
        if !fit {
            self.unseen = others.len();
            return;
        }
        let mut top = top + height + gap;
        for work in others {
            self.row(work.id, top, thin, Pose::Thin);
            top += thin;
        }
    }

    /// All rows are equally high, also for the places that are free. When they would be too low for
    /// their words, only some are in sight, and the chosen one is higher.
    fn rows(&mut self, works: &[&Guest], mut top: f32, room: &Room) {
        let k = self.scale;
        let space = self.bottom - top - 6. * k;
        let many = works.len();
        let alone = self.papers.is_empty() && self.trouble.is_none() && self.new_work.is_none();
        if many == 1 && alone && !works[0].is_over() && !works[0].queued {
            return self.row(works[0].id, top, (OPEN_ALONE * k).min(space), Pose::Open);
        }
        let least = (ROW_LOWEST * k).max(ROW_LEAST);
        let chosen = works.iter().position(|w| Some(w.id) == room.chosen);
        let mut asking: Vec<u32> = self.papers.iter().map(|p| p.0.ask.work).collect();
        asking.dedup();
        let places = many.max(room.places.saturating_sub(asking.len())).max(1);
        let mut height = (THIN * k).min(space / places as f32);
        let mut grows = match chosen {
            Some(_) if height < LOW_ROW * k => (ROW_CHOSEN * k).min(space * 0.5),
            _ => 0.,
        };
        let rest = (places.max(2) - 1) as f32;
        let mut fit = many;
        if height < least || grows > 0. && (space - grows) / rest < least {
            height = least;
            // Below them stands how many are out of sight.
            fit = match grows > 0. {
                true => ((space - grows - least) / least).floor() as usize + 1,
                false => ((space - least) / least).floor() as usize,
            };
            fit = fit.clamp(1, many.max(1));
        } else if grows > 0. {
            height = (space - grows) / rest;
        }
        grows = grows.max(height);
        let mut first = room.first.min(many - fit.min(many));
        if let Some(chosen) = chosen.filter(|_| fit < many) {
            first = first.clamp((chosen + 1).saturating_sub(fit), chosen);
        }
        self.first = first;
        self.above = first;
        self.below = many.saturating_sub(first + fit);
        for (i, work) in works.iter().enumerate().skip(first).take(fit) {
            let height = if Some(i) == chosen { grows } else { height };
            let pose = match work.is_over() {
                true => Pose::Over,
                false if work.queued => Pose::Queued,
                false => Pose::of(height, k),
            };
            self.row(work.id, top, height, pose);
            top += height;
        }
        let runs = works.iter().filter(|w| !w.is_over() && !w.queued).count();
        if places > many && runs < room.places && height > text(16., k) * 1.6 {
            self.free = Some((top, height));
        }
    }

    /// Small pictures on the ground, each under the time of its end or as near to it as there is room.
    fn ground(&mut self, works: &[&Guest]) {
        let k = self.scale;
        let mut right = self.line - 14. * k;
        // Of very many only the newest have a place of their own.
        let places = ((self.line - MARGIN * k) / (46. * k)) as usize;
        let hidden = works.len().saturating_sub(places);
        for (older, work) in works.iter().enumerate().rev() {
            let width = (12. + (work.lines as f32).sqrt() * 1.05) * k;
            let least = (MARGIN + older.saturating_sub(hidden) as f32 * 46.) * k;
            let left = right.min((work.ended + width / 2.).max(least + width)) - width;
            let picture = Picture {
                left,
                top: self.bottom + PICTURES_AT * k,
                width,
                stands: false,
                rows: work.lines.max(1),
                column: width,
                bar: None,
                fits: left >= (MARGIN - 6.) * k,
            };
            self.spots.push((work.id, Spot::Picture(picture)));
            right = left - 7. * k;
        }
    }

    /// The same pictures stand up, the newest at the right.
    fn day(&mut self, works: &[&Guest], width: f32) {
        let k = self.scale;
        let rows = (DAY_HEIGHT / DAY_ROW) as usize;
        let columns = |w: &Guest| w.lines.div_ceil(rows).max(1) as f32;
        let left = MARGIN * k;
        let mut right = self.line.min(width * LINE_OF_DAY) - 36. * k;
        let many = works.len().saturating_sub(1) as f32;
        let gap = match works.len() {
            ..14 => DAY_GAP * k,
            _ if right - left > many * 6. * k * 1.6 => 6. * k,
            // Two hundred are hairs side by side.
            _ => 1.,
        };
        let gaps = gap * many;
        let most = works.iter().map(|w| w.lines).max().unwrap_or(0).max(1);
        let for_each_line = DAY_BAR.min(DAY_HEIGHT / most as f32);
        let all: f32 = works.iter().map(|w| columns(w)).sum();
        let column = ((right - left - gaps) / all.max(1.)).clamp(0.1, 46. * k);
        let least = if works.len() < 14 { 116. * k } else { 0. };
        let wide = |w: &Guest| (columns(w) * column).max(least);
        let sum: f32 = works.iter().map(|w| wide(w)).sum::<f32>();
        let shrinks = ((right - left - gaps) / sum.max(1.)).clamp(0., 1.);
        for work in works.iter().rev() {
            let width = wide(work) * shrinks;
            right -= width;
            let picture = Picture {
                left: right,
                top: self.top + 62. * k,
                width,
                stands: true,
                rows,
                column: column.min(width / columns(work)),
                bar: (works.len() > MANY_OF_DAY).then_some(for_each_line),
                fits: true,
            };
            self.spots.push((work.id, Spot::Picture(picture)));
            right -= gap;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WINDOWS: [(f32, f32); 5] = [
        (960., 600.),
        (1100., 700.),
        (1280., 800.),
        (1920., 1080.),
        (2560., 1440.),
    ];

    fn guests(count: u32) -> Vec<Guest> {
        let guest = |id| Guest {
            id,
            asks: false,
            queued: false,
            merged: false,
            failed: false,
            lines: 700,
            ended: 900.,
        };
        (0..count).map(guest).collect()
    }

    fn asking(guests: &mut [Guest], count: usize) -> Vec<Paper> {
        guests[..count].iter_mut().for_each(|g| g.asks = true);
        let paper = |work| Paper {
            ask: AskId { work, number: 0 },
            open: work == 0,
            need: Some(2000.),
        };
        (0..count as u32).map(paper).collect()
    }

    fn with_rows(guests: &[Guest]) -> Vec<u32> {
        let rows = guests.iter().filter(|g| !g.is_over());
        rows.map(|g| g.id).collect()
    }

    fn lay(size: (f32, f32), view: View, guests: &[Guest], papers: &[Paper]) -> Plan {
        plan(&Room {
            width: size.0,
            height: size.1,
            view,
            guests,
            rows: &with_rows(guests),
            places: 7,
            papers,
            chosen: None,
            first: 0,
            finds: false,
            shut: false,
            trouble: false,
            new_work: None,
        })
    }

    fn rows(plan: &Plan) -> Vec<(f32, f32, Pose)> {
        let row = |spot: &(u32, Spot)| match spot.1 {
            Spot::Row { top, height, pose } => Some((top, height, pose)),
            Spot::Picture(_) => None,
        };
        plan.spots.iter().filter_map(row).collect()
    }

    /// Words of this size need so many pixels.
    fn has_room_for_words(row: &(f32, f32, Pose)) -> bool {
        row.1 >= ROW_LEAST - 0.01
    }

    #[test]
    fn every_row_can_be_read_and_none_covers_another() {
        for size in WINDOWS {
            for count in [2, 6, 10, 40, 120] {
                for asks in [0, 1, 3] {
                    for (chosen, first) in [(None, 0), (Some(count - 1), 0), (Some(3), 30)] {
                        let mut guests = guests(count);
                        let papers = asking(&mut guests, asks.min(count as usize - 1));
                        let plan = plan(&Room {
                            width: size.0,
                            height: size.1,
                            view: View::All,
                            guests: &guests,
                            rows: &with_rows(&guests),
                            places: 7,
                            papers: &papers,
                            chosen,
                            first,
                            finds: false,
                            shut: false,
                            trouble: false,
                            new_work: None,
                        });
                        let mut rows = rows(&plan);
                        rows.retain(|r| r.2 != Pose::Paper);
                        let what = format!("{size:?} {count} {asks} {chosen:?}");
                        assert!(rows.iter().all(has_room_for_words), "{what} {rows:?}");
                        assert!(rows.len() >= rows.len().min(4), "{what}");
                        for pair in rows.windows(2) {
                            assert!(pair[1].0 >= pair[0].0 + pair[0].1 - 0.01, "{what}");
                        }
                        let last = rows.last().unwrap();
                        assert!(last.0 + last.1 <= plan.bottom, "{what}");
                        if let Some((_, top, height)) = plan.papers.last() {
                            assert!(rows[0].0 >= top + height, "{what}");
                        }
                        let there = count as usize - papers.len();
                        assert_eq!(plan.above + rows.len() + plan.below, there, "{what}");
                        let rows_from = papers.len() as u32;
                        let chosen = chosen.filter(|id| (rows_from..count).contains(id));
                        let seen = |id| plan.spots.iter().any(|s| s.0 == id);
                        assert!(
                            chosen.is_none_or(seen),
                            "{what}: the chosen one is in sight"
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn an_opened_work_is_always_large() {
        for size in WINDOWS {
            for asks in [0, 3] {
                let mut guests = guests(40);
                let papers = asking(&mut guests, asks);
                let plan = lay(size, View::One(30), &guests, &papers);
                let row = rows(&plan)[0];
                assert_eq!(row.2, Pose::Alone);
                assert!(row.1 > 0.15 * size.1, "{size:?} {asks} {row:?}");
                assert_eq!(plan.unseen, 39 - asks);
            }
        }
    }

    #[test]
    fn a_work_that_is_over_has_the_window_for_itself() {
        let mut guests = guests(6);
        guests[2].merged = true;
        guests[3].failed = true;
        for (id, pose) in [(2, Pose::Finished), (3, Pose::Ended)] {
            let plan = lay(WINDOWS[3], View::One(id), &guests, &[]);
            assert_eq!(rows(&plan), [(144., 864., pose)]);
        }
    }

    #[test]
    fn works_and_free_places_have_equal_rows() {
        let pose = |size, count| {
            let plan = lay(size, View::All, &guests(count), &[]);
            let rows = rows(&plan);
            assert!(rows.iter().all(|r| r.1 == rows[0].1 && r.2 == rows[0].2));
            (rows.len(), rows[0].2, plan.free.is_some())
        };
        assert_eq!(pose(WINDOWS[3], 6), (6, Pose::Tail(2), true));
        assert_eq!(pose(WINDOWS[3], 7), (7, Pose::Tail(2), false));
        assert_eq!(pose(WINDOWS[3], 10), (10, Pose::Thin, false));
        assert_eq!(pose(WINDOWS[1], 7), (7, Pose::Tail(1), false));
        assert_eq!(pose(WINDOWS[1], 40), (29, Pose::Thin, false));
    }

    #[test]
    fn two_questions_of_one_work_have_two_papers_and_one_band() {
        let mut guests = guests(3);
        let mut papers = asking(&mut guests, 2);
        papers[1].ask = AskId { work: 0, number: 1 };
        guests[1].asks = false;
        let plan = lay(WINDOWS[3], View::All, &guests, &papers);
        assert_eq!(plan.papers.len(), 2);
        assert_eq!(plan.spots.iter().filter(|s| s.0 == 0).count(), 1);
    }

    #[test]
    fn no_row_moves_when_a_work_is_merged() {
        let mut guests = guests(6);
        let all = with_rows(&guests);
        let lay = |guests: &[Guest]| {
            plan(&Room {
                width: 1920.,
                height: 1080.,
                view: View::All,
                guests,
                rows: &all,
                places: 7,
                papers: &[],
                chosen: None,
                first: 0,
                finds: false,
                shut: false,
                trouble: false,
                new_work: None,
            })
        };
        let before = rows(&lay(&guests));
        guests[2].merged = true;
        let plan = lay(&guests);
        let after = rows(&plan);
        assert_eq!(after[2], (before[2].0, before[2].1, Pose::Over));
        assert_eq!((&before[..2], &before[3..]), (&after[..2], &after[3..]));
        assert_eq!(plan.spots.len(), 7, "it has a picture too");
    }

    #[test]
    fn pictures_do_not_touch_each_other_or_the_line() {
        for size in WINDOWS {
            for (view, count) in [
                (View::All, 14),
                (View::Day, 14),
                (View::All, 200),
                (View::Day, 200),
            ] {
                let mut guests = guests(count);
                guests.iter_mut().for_each(|g| g.merged = true);
                let plan = lay(size, view, &guests, &[]);
                let mut right = plan.line;
                for (_, spot) in &plan.spots {
                    let Spot::Picture(picture) = spot else {
                        panic!("a merged work is a picture");
                    };
                    if !picture.fits {
                        continue;
                    }
                    assert!(picture.width > 1.5, "{size:?} {view:?} {picture:?}");
                    assert!(picture.left + picture.width < right);
                    right = picture.left;
                }
                assert!(right >= 23.9, "{size:?} {view:?} {right}");
            }
        }
    }
}
