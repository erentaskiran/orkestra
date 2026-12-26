//! The main scene. A work leaves `main` in the second it starts, opens as its lines are born, and goes
//! down into `main` when it is merged. What stands is painted into a view that the window keeps, and is
//! only built again when something of it has changed. What trembles is drawn above it in every frame.
use std::collections::{BTreeMap, HashMap};
use std::hash::{DefaultHasher, Hash, Hasher};

use gpui_kit::prelude::*;
use gpui_kit::{
    AnyView, Background, Bounds, ContentMask, Context, Hsla, Path, PathBuilder, Window, canvas,
    linear_color_stop, linear_gradient, point, px, size,
};

use super::axis::{Axis, Fold};
use super::band::{Band, Thread, threads};
use super::body::{self, Body, Room};
use super::look::*;
use super::model::{Model, Proof, Time, Work};
use super::motion::{Spring, ease, mix};
use super::paint::{PICTURE, blend};
use super::pen::Pen;
use super::places::Rows;
use super::row::line_of_row;
use super::source::NEVER;
use super::space::Pose;
use super::strokes::Swing;

/// Shapes with their colours, from the furthest to the nearest.
struct Sheet {
    layers: Vec<Layer>,
    /// Where the page begins in the window.
    corner: (f32, f32),
}

struct Layer {
    path: Path,
    paint: Background,
    within: Within,
}

/// A part of the window: left, top, right, bottom.
#[derive(Clone, Copy)]
struct Within([f32; 4]);

impl Within {
    const ALL: Self = Self([-1e4, -1e4, 1e5, 1e5]);

    fn rows(self, from: f32, to: f32) -> Self {
        let [left, top, right, bottom] = self.0;
        Self([left, top.max(from), right, bottom.min(to)])
    }
}

impl Sheet {
    fn new(corner: (f32, f32)) -> Self {
        let layers = Vec::new();
        Self { layers, corner }
    }

    fn add(&mut self, mut path: PathBuilder, paint: impl Into<Background>, within: Within) {
        path.translate(at(self.corner.0, self.corner.1));
        if let Ok(path) = path.build() {
            let paint = paint.into();
            self.layers.push(Layer {
                path,
                paint,
                within,
            });
        }
    }

    fn rect(&mut self, [left, top, right, bottom]: [f32; 4], color: Hsla, within: Within) {
        if right <= left || bottom <= top {
            return;
        }
        let mut path = PathBuilder::fill();
        path.add_polygon(
            &[
                at(left, top),
                at(right, top),
                at(right, bottom),
                at(left, bottom),
            ],
            true,
        );
        self.add(path, color, within);
    }

    /// Paints a path with a colour for each height, from the lower end of the path to its upper one.
    fn upwards(
        &mut self,
        mut path: PathBuilder,
        [top, bottom]: [f32; 2],
        stops: &[(f32, Hsla)],
        within: Within,
    ) {
        path.translate(at(self.corner.0, self.corner.1));
        let Ok(path) = path.build() else {
            return;
        };
        let part = |y: f32| (bottom - y) / (bottom - top);
        let last = stops.len() - 2;
        for (i, pair) in stops.windows(2).enumerate() {
            let (low, high) = (pair[0], pair[1]);
            let paint = linear_gradient(
                0.,
                linear_color_stop(low.1, part(low.0)),
                linear_color_stop(high.1, part(high.0)),
            );
            let from = if i == last { -1e4 } else { high.0.round() };
            let to = if i == 0 { 1e5 } else { low.0.round() };
            self.layers.push(Layer {
                path: path.clone(),
                paint,
                within: within.rows(from, to),
            });
        }
    }

    fn paint(&self, window: &mut Window) {
        for layer in &self.layers {
            let [left, top, right, bottom] = layer.within.0;
            let area = size(px(right - left), px((bottom - top).max(0.)));
            let corner = at(self.corner.0 + left, self.corner.1 + top);
            let bounds = Bounds::new(corner, area);
            window.with_content_mask(Some(ContentMask { bounds }), |window| {
                window.paint_path(layer.path.clone(), layer.paint);
            });
        }
    }
}

fn at(x: f32, y: f32) -> gpui_kit::Point<gpui_kit::Pixels> {
    point(px(x), px(y))
}

/// One path for each colour.
#[derive(Default)]
struct Colours(Vec<(Hsla, PathBuilder)>);

impl Colours {
    fn of(&mut self, color: Hsla) -> &mut PathBuilder {
        let known = self.0.iter().position(|(c, _)| *c == color);
        let place = known.unwrap_or_else(|| {
            self.0.push((color, PathBuilder::fill()));
            self.0.len() - 1
        });
        &mut self.0[place].1
    }
}

/// The view that the window keeps from frame to frame.
struct Standing {
    sheet: Sheet,
    ground: Hsla,
}

impl Render for Standing {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let this = cx.entity();
        canvas(
            |_, _, _| (),
            move |bounds, (), window, cx| {
                #[cfg(feature = "measure")]
                let _time = super::measure::Watch::start("the standing part painted");
                let this = this.read(cx);
                window.paint_quad(gpui_kit::fill(bounds, this.ground));
                this.sheet.paint(window);
            },
        )
        .size_full()
    }
}

/// A work that is over, as it was at its end.
struct Past {
    known: (u64, u64),
    threads: Vec<Thread>,
}

#[derive(Default)]
pub struct River {
    past: HashMap<u32, Past>,
    /// The works that run without live events: strings that only say how far the stages have come.
    staged: HashMap<u32, Vec<Thread>>,
    /// When a way began to grow while someone watched, on the clock of the window.
    starts: HashMap<u32, f64>,
    merges: HashMap<u32, f64>,
    /// How far a way back lands beside the place that it wants, because others are there.
    aside: HashMap<u32, Spring>,
    /// Where the ways back come to `main`, and where their bodies end.
    landings: HashMap<u32, Landing>,
    bodies: HashMap<u32, Body>,
    /// The scale of time with which the standing part was built.
    axis: Option<Axis>,
    key: u64,
    view: Option<AnyView>,
}

#[derive(Clone, Copy)]
struct Landing {
    x: f32,
    /// Between these two the body runs together. At the second it bends down.
    from: f32,
    to: f32,
    /// The second of the merge. The end moves away from it only when the next work is too near.
    merge: f32,
}

/// All that decides about the form of the river.
pub struct Scene<'a> {
    pub model: &'a Model,
    pub fold: &'a Fold,
    pub bands: &'a BTreeMap<u32, Band>,
    pub rows: &'a Rows,
    pub axis: Axis,
    pub look: Look,
    pub scale: f32,
    /// The lower end of the rows.
    pub bottom: f32,
    pub at: Time,
    pub now: f64,
    /// None for no motion.
    pub seconds: Option<f32>,
    /// Where the page begins in the window.
    pub corner: (f32, f32),
    /// What happens now is seen as it happens, and not after a jump.
    pub watched: bool,
    /// How much of the ways and of the works before is to be seen, and of one work that has the window.
    pub rows_shown: f32,
    pub one: f32,
}

/// A row of the main view, and the part of it that the strings fill.
#[derive(Clone, Copy)]
struct Row {
    work: u32,
    runs: bool,
    top: f32,
    bottom: f32,
    /// So far below the middle a way back out of it has turned down.
    turn: f32,
}

impl Row {
    fn middle(self) -> f32 {
        (self.top + self.bottom) / 2.
    }
}

/// A way between `main` and the middle of a row.
#[derive(Clone, Copy)]
struct Way {
    from: f32,
    to: f32,
    middle: f32,
    turn: f32,
    up: bool,
    hot: f32,
    shown: f32,
    within: Within,
}

#[derive(Clone, Copy, PartialEq)]
enum Pass {
    /// The quiet shapes far behind everything.
    Far,
    /// Their turns and their light, and the ways near by.
    Near,
    /// What just happens, before all others.
    Front,
}

impl River {
    /// Where the small picture of a merged work lies: under the end of its way.
    pub fn landing(&self, work: u32) -> Option<f32> {
        self.landings.get(&work).map(|l| l.x)
    }

    pub fn body(&self, work: u32) -> Option<&Body> {
        self.bodies.get(&work)
    }

    pub fn view(&self) -> Option<AnyView> {
        self.view.clone()
    }

    pub fn forget(&mut self) {
        self.past.clear();
    }

    pub fn moves(&self, now: f64) -> bool {
        let fresh = |all: &HashMap<u32, f64>| all.values().any(|start| now - start < WAY_IN_FRONT);
        self.aside.values().any(Spring::moves) || fresh(&self.starts) || fresh(&self.merges)
    }

    /// Takes the moment, and builds the standing part again if it has changed.
    pub fn flow<T>(&mut self, scene: &Scene, cx: &mut Context<T>) {
        self.remember(scene);
        self.land(scene);
        let key = self.key(scene);
        if self.view.is_some() && self.key == key {
            return;
        }
        #[cfg(feature = "measure")]
        let _time = super::measure::Watch::start("the standing part built");
        self.key = key;
        self.axis = Some(scene.axis);
        let sheet = self.build(scene);
        let ground = scene.look.ground;
        // A view that was painted once is only painted again when it is another one.
        self.view = Some(cx.new(|_| Standing { sheet, ground }).into());
    }

    /// What has the same key looks the same.
    fn key(&self, scene: &Scene) -> u64 {
        let mut all = DefaultHasher::new();
        let mut add = |number: f32| number.to_bits().hash(&mut all);
        scene.axis.numbers().into_iter().for_each(&mut add);
        add(scene.look.ground.l);
        let (left, top) = scene.corner;
        for number in [
            scene.scale,
            scene.bottom,
            scene.rows_shown,
            scene.one,
            left,
            top,
        ] {
            add(number);
        }
        for landing in scene
            .rows
            .stays()
            .filter_map(|s| self.landings.get(&s.1.work))
        {
            add(landing.x);
        }
        for start in self.starts.values().chain(self.merges.values()) {
            add((scene.now - start).min(WAY_IN_FRONT) as f32);
        }
        scene.heats().for_each(|heat| heat.to_bits().hash(&mut all));
        for band in scene.bands.values() {
            band.form(scene.now).hash(&mut all);
        }
        for work in &scene.model.works {
            (work.id, work.edition).hash(&mut all);
        }
        scene.fold.mark().hash(&mut all);
        all.finish()
    }

    fn remember(&mut self, scene: &Scene) {
        self.staged.clear();
        for band in scene.bands.values().filter(|b| b.threads.is_empty()) {
            if let Some(work) = scene.model.find(band.id) {
                let threads = by_stage(work, scene.fold, scene.at);
                self.staged.insert(band.id, threads);
            }
        }
        let fold = scene.fold.mark();
        let over = scene.rows.stays().filter(|(_, s)| s.end <= scene.at);
        for (_, stay) in over {
            let Some(work) = scene.model.find(stay.work) else {
                continue;
            };
            let known = (work.edition, fold);
            if self.past.get(&stay.work).is_none_or(|p| p.known != known) {
                let mut threads = threads(work, scene.fold, stay.end);
                if threads.is_empty() {
                    threads = by_stage(work, scene.fold, stay.end);
                }
                self.past.insert(stay.work, Past { known, threads });
            }
        }
        let now = scene.now;
        for (_, stay) in scene.rows.stays() {
            let age = scene.at - stay.start;
            if !scene.watched {
                self.starts.remove(&stay.work);
                self.merges.remove(&stay.work);
            } else if (0. ..30.).contains(&age) && stay.end > scene.at {
                self.starts.entry(stay.work).or_insert(now);
            }
            let band = scene.bands.get(&stay.work);
            let flies = band.is_some_and(|b| b.merged.is_some() && b.merges.moves());
            if scene.watched && flies && scene.at - stay.end < 60. {
                self.merges.insert(stay.work, now);
            }
        }
    }

    fn rows(scene: &Scene) -> Vec<Row> {
        let k = scene.scale;
        let rows = scene.rows.works().iter();
        let bands = rows.filter_map(|id| scene.bands.get(id));
        let bands = bands.filter(|b| {
            matches!(b.pose, Pose::Thin | Pose::Tail(_) | Pose::Over) && b.height.at >= 9.
        });
        bands
            .map(|band| {
                let (top, bottom) = band.body(k);
                let end = band.top.at + band.height.at + ROW_GAP * k / 2.;
                Row {
                    work: band.id,
                    runs: scene.is_running(band.id),
                    top,
                    bottom,
                    turn: (end - (top + bottom) / 2.).max(WAY_TURN_LEAST * k),
                }
            })
            .collect()
    }

    /// The place where a way up stands: beside the start of the work, so that its curve ends at the
    /// first line.
    fn rises_at(&self, scene: &Scene, work: u32) -> Option<f32> {
        let k = scene.scale;
        let axis = scene.axis_of(work);
        let start = axis.x(scene.fold.drawn(scene.model.find(work)?.start()?));
        let first = self.first_line(scene, work);
        let half = WAY_HALF * k;
        let right = first.map_or(half, |first| (axis.x(first) - start - half).clamp(0., half));
        Some((start + right).min(axis.line - 18. * k))
    }

    fn threads<'a>(&'a self, scene: &'a Scene, work: u32) -> Option<&'a [Thread]> {
        Some(match scene.is_running(work) {
            true => match self.staged.get(&work) {
                Some(staged) => staged,
                None => &scene.bands.get(&work)?.threads,
            },
            false => &self.past.get(&work)?.threads,
        })
    }

    /// The last time at which a line was born while no other lived.
    fn lives_again(&self, scene: &Scene, work: u32) -> Option<f64> {
        lives_again(self.threads(scene, work)?)
    }

    /// When its first line was written.
    fn first_line(&self, scene: &Scene, work: u32) -> Option<f64> {
        let threads = self.threads(scene, work)?;
        let births = threads.iter().map(|t| t.climb[0]);
        births.reduce(f64::min).filter(|born| *born < NEVER)
    }

    /// Finds a place for every way back: free of the others, and left of the next work in its row.
    fn land(&mut self, scene: &Scene) {
        let k = scene.scale;
        let rows = Self::rows(scene);
        let lowest = rows.iter().map(|r| r.middle()).fold(0., f32::max);
        let mut taken: Vec<f32> = Vec::new();
        let mut lands: Vec<(u32, Time, Row)> = Vec::new();
        for row in &rows {
            for (_, stay) in scene.rows.beside(row.work) {
                let is_row = stay.work == row.work;
                if stay.start > scene.at || stay.end > scene.at && !is_row {
                    continue;
                }
                taken.extend(self.rises_at(scene, stay.work).filter(|x| *x > -60. * k));
                let merged = scene.model.find(stay.work).filter(|w| w.merged(scene.at));
                if merged.is_some() {
                    lands.push((stay.work, stay.end, *row));
                }
            }
        }
        lands.sort_by(|a, b| a.1.total_cmp(&b.1));
        self.landings.clear();
        let line = scene.axis.line;
        for (work, end, row) in lands {
            let end_x = scene.axis.x(scene.fold.drawn(end));
            if end_x < (MARGIN - 200.) * k {
                continue;
            }
            let next = scene.rows.beside(row.work).map(|(_, s)| s);
            let next = next.filter(|s| end <= s.start && s.start <= scene.at);
            let next = next.min_by(|a, b| a.start.total_cmp(&b.start));
            let next = next.and_then(|s| self.rises_at(scene, s.work));
            let next = next.map_or(f32::INFINITY, |x| x - WAY_HALF * k);
            let far = if row.middle() >= lowest - 2. * k {
                LANDS
            } else {
                LANDS_FAR
            };
            let most = (line - 26. * k).min(next - (10. + WAY_HALF) * k);
            let wish = (end_x + far * k).min(most);
            let apart = (2. * WAY_HALF + 9.) * k;
            // Never to the left: a way comes out of the end of its own body.
            let free = |x: &f32| *x <= most && taken.iter().all(|other| (other - x).abs() >= apart);
            let step = |i: i32| wish + i as f32 * 8. * k;
            let x = (0..=10).map(step).find(free).unwrap_or(wish);
            taken.push(x);
            let aside = self.aside.entry(work).or_insert(Spring::new(x - wish));
            aside.goal = x - wish;
            aside.step(scene.seconds.filter(|_| scene.watched), SPRING);
            let x = (wish + aside.at).min(most);
            let to = end_x.min(x - WAY_BEND * k);
            let long = self.runs_together(scene, work, end_x, to);
            let landing = Landing {
                x,
                from: to - long,
                to,
                merge: end_x,
            };
            self.landings.insert(work, landing);
        }
        let landings = &self.landings;
        self.aside.retain(|work, _| landings.contains_key(work));
    }

    /// How long the last part is over which a merged body runs together: never more than half of what is
    /// white, and never more than half of all.
    fn runs_together(&self, scene: &Scene, work: u32, merge: f32, to: f32) -> f32 {
        let k = scene.scale;
        let threads = self.past.get(&work).map_or(&[][..], |past| &past.threads);
        let reviewed = threads.iter().filter(|t| t.stands);
        let reviewed = reviewed.map(|t| t.climb[Proof::Reviewed as usize]);
        let white = reviewed.fold(NEVER, f64::min);
        let white = if white < NEVER {
            (merge - scene.axis.x(white)).max(0.)
        } else {
            0.
        };
        let first = self.first_line(scene, work);
        let first = first.map_or(to, |born| scene.axis.x(born)).max(-20. * k);
        let long = (white / 2.).max(FUNNEL_WHITE * k).min(FUNNEL_LONG * k);
        long.min((to - first) / 2.).max(FUNNEL_LEAST * k)
    }

    fn build(&mut self, scene: &Scene) -> Sheet {
        let mut sheet = Sheet::new(scene.corner);
        let rows = Self::rows(scene);
        let lowest = rows
            .iter()
            .copied()
            .max_by(|a, b| a.middle().total_cmp(&b.middle()));
        if scene.rows_shown > 0.02 {
            for pass in [Pass::Far, Pass::Near] {
                for row in &rows {
                    self.ways(&mut sheet, scene, *row, lowest, pass);
                }
            }
            for row in &rows {
                self.works_before(&mut sheet, scene, *row);
            }
        }
        self.bodies.clear();
        let running = scene.bands.values();
        for band in running.filter(|b| b.merges.at <= PICTURE && b.flows.at > 0.02) {
            if let Some(body) = self.running(&mut sheet, scene, band) {
                self.bodies.insert(band.id, body);
            }
        }
        if scene.rows_shown > 0.02 && scene.seconds.is_some() {
            for row in &rows {
                self.ways(&mut sheet, scene, *row, lowest, Pass::Front);
            }
        }
        sheet
    }

    /// All ways that belong to a row: up and down of those before, and up of the one that runs.
    fn ways(&self, sheet: &mut Sheet, scene: &Scene, row: Row, lowest: Option<Row>, pass: Pass) {
        let k = scene.scale;
        let part = |since: Option<&f64>| {
            let age = since.map_or(NEVER, |since| scene.now - since);
            (WAY_IN_FRONT - age).clamp(0., 1.) as f32
        };
        for (_, stay) in scene.rows.beside(row.work) {
            let runs = stay.work == row.work && row.runs;
            if !runs && !self.is_seen(scene, stay.work, stay.end) || stay.start > scene.at {
                continue;
            }
            let front = part(self.starts.get(&stay.work));
            let share = if pass == Pass::Front {
                front
            } else {
                1. - front
            };
            let started = heat(scene.at - stay.start, HOT, HOT_ENDS);
            if let Some(mut way) = self.rise(scene, stay.work, row.middle(), row.turn) {
                (way.hot, way.shown) = (started, share * scene.rows_shown);
                self.way(sheet, scene, way, lowest, pass);
            }
            let Some(landing) = self.landings.get(&stay.work).filter(|_| !runs) else {
                continue;
            };
            let band = scene.bands.get(&stay.work);
            let merges = band.map_or(1., |b| b.merges.at);
            let front = part(self.merges.get(&stay.work));
            let share = if pass == Pass::Front {
                front
            } else {
                1. - front
            };
            let top = row.middle() - 20. * k;
            let high = scene.main() - top;
            let way = Way {
                from: landing.to - 1.,
                to: landing.x,
                middle: row.middle(),
                turn: row.turn,
                up: false,
                hot: heat(scene.at - stay.end, HOT_MERGED, HOT_MERGED_ENDS),
                shown: share * scene.rows_shown,
                within: Within::ALL.rows(-1e4, top + high * ease(merges * 1.5) + 1.),
            };
            self.way(sheet, scene, way, lowest, pass);
        }
    }

    /// A work that is over and not yet out of sight.
    fn is_seen(&self, scene: &Scene, work: u32, end: Time) -> bool {
        let there = self.past.get(&work).is_some_and(|p| !p.threads.is_empty());
        let x = scene.axis.x(scene.fold.drawn(end));
        let lies = scene.bands.get(&work);
        let lies = lies.is_none_or(|b| b.merged.is_none() || b.merges.at > PICTURE);
        there && lies && end <= scene.at && x >= (MARGIN + 30.) * scene.scale
    }

    /// The way of a work from `main` to its first line.
    fn rise(&self, scene: &Scene, work: u32, middle: f32, turn: f32) -> Option<Way> {
        let k = scene.scale;
        let from = self.rises_at(scene, work).filter(|x| *x > -60. * k)?;
        let axis = scene.axis_of(work);
        let to = self.first_line(scene, work);
        let to = to.map_or(axis.line, |first| axis.x(first) + 14. * k);
        // Where no line lives the strings of the way run on, so that the river never breaks.
        let again = self.lives_again(scene, work);
        let to = again.map_or(to, |born| to.max(axis.x(born) + 14. * k));
        let start = self.starts.get(&work);
        let grown = start.map_or(1., |start| ease(((scene.now - start) / WAY_GROWS) as f32));
        let top = mix(scene.main(), middle - 20. * k, grown);
        Some(Way {
            from,
            to: to.max(from + 20. * k),
            middle,
            turn,
            up: true,
            hot: 0.,
            shown: 1.,
            within: match grown < 1. {
                true => Within::ALL.rows(top, 1e5),
                false => Within::ALL,
            },
        })
    }

    fn way(&self, sheet: &mut Sheet, scene: &Scene, way: Way, lowest: Option<Row>, pass: Pass) {
        let k = scene.scale;
        // The pictures of the merged works lie before the lower end.
        let foot = scene.main() - if way.up { 0. } else { 40. * k };
        if way.shown < 0.02 || foot - way.middle < 4. {
            return;
        }
        let below = lowest.filter(|l| pass != Pass::Front && way.middle < l.middle() - 2. * k);
        if let Some(lowest) = below {
            return far_way(sheet, scene, way, foot, lowest.bottom, pass);
        }
        if pass == Pass::Far {
            return;
        }
        let (look, high) = (scene.look, foot - way.middle);
        let hot = |color: Hsla, part: f32| blend(color, look.hot, way.hot * part);
        let shown = |color: Hsla| color.opacity(way.shown);
        let river = look.river;
        let (light, dark) = (river[4], river[1]);
        let end = hot(if way.up { river[0] } else { light }, 1.);
        let between = match way.up {
            true => blend(river[0], dark, 0.75),
            false => blend(dark, light, 0.2),
        };
        let between = hot(between, if pass == Pass::Front { 1. } else { 0.55 });
        let near = if way.up {
            0.5
        } else {
            (150. * k / high).min(0.45)
        };
        let curve = (way.to - way.from).abs().min(WAY_CURVE * k);
        let form = Form {
            curve,
            drop: high,
            foot,
        };
        let standing = if way.up { way.from } else { way.to };
        if pass == Pass::Near {
            let mut ground = PathBuilder::stroke(px((2. * WAY_HALF + 8.) * k));
            form.string(&mut ground, way, 0.);
            sheet.add(ground, shown(look.ground), way.within);
        } else if (way.to - way.from).abs() < 40. * k {
            let (above, below) = if way.up { (16., 0.) } else { (52., 40.) };
            let half = 20. * k;
            let area = [
                standing - half,
                way.middle + above * k,
                standing + half,
                scene.main() - below * k,
            ];
            sheet.rect(area, shown(look.ground), way.within);
        }
        let stops = [
            (foot, shown(hot(light, 1.))),
            (foot - near * high, shown(between)),
            (way.middle + near * high, shown(between)),
            (way.middle, shown(end)),
        ];
        // The two in the middle are the same place on a way up.
        let stops = if way.up {
            vec![stops[0], stops[1], stops[3]]
        } else {
            stops.to_vec()
        };
        let top = way.middle - half_of_way(k);
        sheet.upwards(form.strings(way, k), [top, foot], &stops, way.within);
    }

    /// The bodies of the works that had the place of a row before.
    fn works_before(&self, sheet: &mut Sheet, scene: &Scene, row: Row) {
        let k = scene.scale;
        for (_, stay) in scene.rows.beside(row.work) {
            if !self.is_seen(scene, stay.work, stay.end) {
                continue;
            }
            let (Some(past), Some(work)) = (self.past.get(&stay.work), scene.model.find(stay.work))
            else {
                continue;
            };
            let end = scene.fold.drawn(stay.end);
            let landing = self.landings.get(&stay.work);
            let band = scene.bands.get(&stay.work);
            // While its lines go to `main`, the place beside the letters closes.
            let flies = band.filter(|b| b.merged.is_some() && b.merges.at < 0.995);
            let hand = flies.map_or(&[][..], |b| &b.live.lines);
            let pieces = body::of_row(&past.threads, hand, end, row.bottom - row.top, k);
            let room = Room {
                top: row.top,
                bottom: row.bottom,
                scale: k,
                mass: mass(&past.threads, hand.len()),
                hand: line_of_row(k) * flies.map_or(0., |b| 1. - b.merges.at),
                lens: false,
                run: landing.map(|l| {
                    let merges = band.map_or(1., |b| b.merges.at);
                    (l.from, mix(l.merge, l.to, ease(merges * 1.5)))
                }),
            };
            let Some(body) = Body::new(pieces, scene.axis, end, room) else {
                continue;
            };
            let ink = Ink {
                axis: scene.axis,
                look: scene.look,
                now: end,
                hot: false,
                torn: !work.facts.merged,
                broken: 0.,
                shown: scene.rows_shown,
                from: f32::NEG_INFINITY,
                to: f32::INFINITY,
                swing: None,
            };
            stand_on_ground(sheet, &body, ink);
            strings(sheet, &body, ink);
        }
    }

    /// The body of a work that runs, without the part of it that trembles.
    fn running(&self, sheet: &mut Sheet, scene: &Scene, band: &Band) -> Option<Body> {
        let k = scene.scale;
        let axis = scene.axis.back(band.behind.at);
        let page = band.pose.is_open();
        let staged = self.staged.get(&band.id);
        let lens = page && staged.is_none();
        let shown = band.shown.at * band.flows.at;
        let shown = shown * if page { 1. } else { 1. - 0.4 * scene.one };
        let now = axis.drawn(axis.line);
        let (top, bottom) = match page {
            false => band.body(k),
            true => {
                let rows = band.threads.iter().zip(&band.rows);
                let mut rows = rows.filter(|(t, _)| t.stands).map(|(_, r)| r);
                let first = rows.next();
                let last = rows.next_back().or(first);
                match first.zip(last) {
                    Some((first, last)) => (first.top, last.top + last.height),
                    None => band.body(k),
                }
            }
        };
        let middle = (top + bottom) / 2.;
        if page && let Some(way) = self.rise(scene, band.id, middle, 0.) {
            self.way(sheet, scene, Way { shown, ..way }, None, Pass::Near);
        }
        let hand = match band.pose {
            Pose::Tail(_) => &band.live.lines[..],
            _ => &[],
        };
        let pieces = match staged {
            Some(staged) => body::of_row(staged, &[], now, bottom - top, k),
            None if page => body::of_page(&band.threads, &band.rows, k),
            None => body::of_row(&band.threads, hand, now, bottom - top, k),
        };
        let room = Room {
            top,
            bottom,
            scale: k,
            mass: staged.map_or(band.mass.at, |staged| mass(staged, 0)),
            hand: line_of_row(k),
            lens,
            run: None,
        };
        let body = Body::new(pieces, axis, now, room)?;
        let ink = Ink {
            shown,
            to: Swing::new(band, axis.line, k, scene.now).edge(),
            ..Ink::of(scene.look, axis, band, scene.now)
        };
        stand_on_ground(sheet, &body, ink);
        strings(sheet, &body, ink);
        Some(body)
    }

    /// The ends of the strings while they tremble, from where the standing part leaves them.
    pub fn ends(&self, pen: &mut Pen, band: &Band, now: f64) {
        let Some((body, axis)) = self.bodies.get(&band.id).zip(self.axis) else {
            return;
        };
        let axis = axis.back(band.behind.at);
        let swing = Swing::new(band, axis.line, body.room.scale, now);
        let edge = swing.edge();
        if edge == f32::INFINITY {
            return;
        }
        #[cfg(feature = "measure")]
        let _time = super::measure::Watch::start("trembling ends");
        let ink = Ink {
            shown: band.shown.at * band.flows.at,
            from: edge,
            swing: Some(&swing),
            ..Ink::of(pen.look, axis, band, now)
        };
        let mut sheet = Sheet::new(pen.corner);
        strings(&mut sheet, body, ink);
        sheet.paint(pen.window);
    }
}

impl Scene<'_> {
    /// How new the ways are: they lose their colour while nothing else happens.
    fn heats(&self) -> impl Iterator<Item = f32> {
        self.rows.stays().flat_map(|(_, stay)| {
            let merged = heat(self.at - stay.end, HOT_MERGED, HOT_MERGED_ENDS);
            let started = heat(self.at - stay.start, HOT, HOT_ENDS);
            let part = |heat: f32| (heat * 50.).ceil() / 50.;
            let is = |time: Time| f32::from(u8::from(time <= self.at));
            [part(started), part(merged), is(stay.start), is(stay.end)]
        })
    }

    /// The upper edge of `main`.
    fn main(&self) -> f32 {
        self.bottom + GROUND_AT * self.scale
    }

    fn is_running(&self, work: u32) -> bool {
        let stay = self.rows.stay(work);
        stay.is_some_and(|s| s.start <= self.at && self.at < s.end)
    }

    /// A work that stands still keeps its scale of time.
    fn axis_of(&self, work: u32) -> Axis {
        let behind = self.bands.get(&work).map_or(0., |b| b.behind.at);
        self.axis.back(behind)
    }
}

/// Without live events nobody knows a line. Then as many strings as fill a row begin when the code was
/// begun, and each stage that they have come through since the last repair gives them its colour.
fn by_stage(work: &Work, fold: &Fold, at: Time) -> Vec<Thread> {
    let Some(climb) = work.climb_by_stage(at) else {
        return Vec::new();
    };
    let climb = climb.map(|t| if t == NEVER { NEVER } else { fold.drawn(t) });
    let proof = Proof::ALL
        .into_iter()
        .rfind(|p| climb[*p as usize] != NEVER);
    let string = |place: u32| Thread {
        id: place,
        // Neighbours of one file would become one string.
        source: place as usize,
        stands: true,
        broken: false,
        held: true,
        out: false,
        falls: false,
        proof: proof.unwrap_or(Proof::Written),
        born: at,
        few: false,
        climb,
        died: NEVER,
        indent: 0,
        letters: 1,
    };
    (0..STRINGS_OF_ROW as u32).map(string).collect()
}

/// The lines that live, without those beside the letters.
pub fn mass(threads: &[Thread], at_hand: usize) -> f32 {
    let lines = threads.iter().filter(|t| t.stands && t.letters > 0);
    lines.count().saturating_sub(at_hand).max(1) as f32
}

fn lives_again(threads: &[Thread]) -> Option<f64> {
    let seen = threads.iter().filter(|t| t.letters > 0);
    let mut events: Vec<(f64, i32)> = Vec::new();
    for thread in seen {
        events.push((thread.climb[0], 1));
        if !thread.stands {
            events.push((thread.died, -1));
        }
    }
    events.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
    let mut alive = 0;
    let mut last = None;
    for (at, change) in events {
        if alive == 0 && change > 0 {
            last = Some(at);
        }
        alive += change;
    }
    last
}

fn half_of_way(k: f32) -> f32 {
    let apart = (WAY_STRINGS - 1) as f32 / 2. * WAY_APART;
    (apart + WAY_THICK / 2.) * k
}

/// The curve of a way: how wide it is, how deep, and where the way ends.
struct Form {
    curve: f32,
    drop: f32,
    foot: f32,
}

impl Form {
    /// One string, so far from the middle of the way.
    fn string(&self, path: &mut PathBuilder, way: Way, off: f32) {
        let Self { curve, drop, foot } = *self;
        let (x, side) = match way.up {
            true => (way.from + off, 1.),
            false => (way.to - off, -1.),
        };
        let centre = if way.up { way.from } else { way.to };
        let y = way.middle + off;
        let bend = (
            at(x, way.middle + drop * 0.45 + off),
            at(centre + side * curve * 0.42 + side * off, y),
        );
        let level = match way.up {
            true => way.to.max(way.from + curve),
            false => way.from,
        };
        path.move_to(at(x, foot));
        path.line_to(at(x, way.middle + drop));
        path.cubic_bezier_to(at(centre + side * curve, y), bend.0, bend.1);
        path.line_to(at(level, y));
    }

    fn strings(&self, way: Way, k: f32) -> PathBuilder {
        let mut path = PathBuilder::stroke(px(WAY_THICK * k));
        for off in strings_of_way(k) {
            self.string(&mut path, way, off);
        }
        path
    }
}

fn strings_of_way(k: f32) -> impl Iterator<Item = f32> {
    let middle = (WAY_STRINGS - 1) as f32 / 2.;
    (0..WAY_STRINGS).map(move |i| (i as f32 - middle) * WAY_APART * k)
}

/// A way that crosses other rows turns down at once and falls at one place. As far as the lowest row it
/// is one quiet shape behind everything, and only below it it has light.
fn far_way(sheet: &mut Sheet, scene: &Scene, way: Way, foot: f32, below: f32, pass: Pass) {
    let (k, look) = (scene.scale, scene.look);
    let shown = |color: Hsla| color.opacity(way.shown);
    let hot = |color: Hsla| blend(color, look.hot, way.hot);
    let quiet = blend(look.ground, look.river[0], look.quiet);
    let quiet = blend(quiet, look.hot, way.hot * 0.45);
    let form = |foot: f32| Form {
        curve: (way.to - way.from).abs().min(WAY_CURVE_FAR * k),
        drop: way.turn.min(foot - way.middle),
        foot,
    };
    if pass == Pass::Far {
        let mut path = PathBuilder::stroke(px(2. * WAY_HALF * k));
        form(below + 0.5).string(&mut path, way, 0.);
        return sheet.add(path, shown(quiet), way.within);
    }
    let end = way.middle + way.turn.min(foot - way.middle);
    let row = look.river[if way.up { 0 } else { 4 }];
    let stops = [
        (end, shown(quiet)),
        (mix(way.middle, end, 0.1), shown(hot(row))),
    ];
    let top = way.middle - half_of_way(k);
    sheet.upwards(form(end).strings(way, k), [top, end], &stops, way.within);
    if foot <= below {
        return;
    }
    let x = if way.up { way.from } else { way.to };
    let half = (WAY_HALF + 4.) * k;
    let area = [x - half, below, x + half, foot];
    sheet.rect(area, shown(look.ground), way.within);
    let mut path = PathBuilder::stroke(px(WAY_THICK * k));
    for off in strings_of_way(k) {
        path.move_to(at(x + off, below));
        path.line_to(at(x + off, foot));
    }
    let light = shown(hot(look.river[4]));
    let stops = [
        (foot, light),
        (mix(below, foot, 0.45), light),
        (below, shown(quiet)),
    ];
    sheet.upwards(path, [below, foot], &stops, way.within);
}

/// How the strings of a body are drawn.
#[derive(Clone, Copy)]
struct Ink<'a> {
    axis: Axis,
    look: Look,
    /// The time at which the body ends.
    now: f64,
    /// What was just written is yellow.
    hot: bool,
    /// It ended without a merge: every string stops at its own place, and its end hangs.
    torn: bool,
    /// How far those of a failing test have let go.
    broken: f32,
    shown: f32,
    from: f32,
    to: f32,
    swing: Option<&'a Swing>,
}

impl Ink<'_> {
    fn of(look: Look, axis: Axis, band: &Band, now: f64) -> Self {
        Self {
            axis,
            look,
            now: axis.drawn(axis.line),
            hot: true,
            torn: false,
            broken: band.let_go(now),
            shown: 1.,
            from: f32::NEG_INFINITY,
            to: f32::INFINITY,
            swing: None,
        }
    }
}

/// The ground on which a body lies, so that the ways behind it do not shine through.
fn stand_on_ground(sheet: &mut Sheet, body: &Body, ink: Ink) {
    let around = AROUND_BODY * body.room.scale;
    let upper = body.edges().map(|(x, top, _)| at(x, top - around));
    let lower = body.edges().rev().map(|(x, _, foot)| at(x, foot + around));
    let mut path = PathBuilder::fill();
    path.add_polygon(&upper.chain(lower).collect::<Vec<_>>(), true);
    sheet.add(path, ink.look.ground.opacity(ink.shown), Within::ALL);
}

fn strings(sheet: &mut Sheet, body: &Body, ink: Ink) {
    let k = body.room.scale;
    let look = ink.look;
    let mut colours = Colours::default();
    let mut above = Colours::default();
    let (left, end) = (body.left(), body.end());
    for (i, piece) in body.pieces.iter().enumerate().filter(|(_, p)| !p.hidden) {
        let own_end = piece
            .died
            .map_or(end, |died| (ink.axis.x(died) + (CLOSES - 1.) * k).min(end));
        let broken = if piece.broken { ink.broken } else { 0. };
        for (step, from, to) in body.parts(i, ink.now) {
            let mut color = look.river[step];
            if broken > 0. {
                color = blend(color, look.red, broken * 1.6);
            }
            let from = ink.axis.x(from).max(left);
            let is_last = to >= ink.now;
            let mut to = if is_last {
                own_end
            } else {
                ink.axis.x(to).min(own_end)
            };
            let mut hangs = 0.;
            if is_last && piece.died.is_none() {
                hangs = broken;
                to -= SNAP_BACK * k * hangs;
            }
            let torn = ink.torn && is_last && piece.died.is_none();
            if torn {
                let own = TORN_FROM + (i * 17 % 5) as f32 * TORN_STEP;
                to = (to - own * k).max(from + 1.);
            }
            let part = Part {
                piece: i,
                from: from.max(ink.from),
                to: to.min(ink.to),
                thick: THICK_IN_ROW[step],
                hangs,
                end: to,
            };
            let color = color.opacity(ink.shown);
            if torn {
                hanging_end(colours.of(color), body, i, to);
            }
            match step == Proof::Tried as usize {
                true => dashes(colours.of(color), body, part, ink.swing),
                false => ribbon(colours.of(color), body, part, ink.swing),
            }
        }
        let hot = heat(ink.now - piece.newest, HOT, HOT_ENDS);
        if ink.hot && hot > 0. && piece.died.is_none() && broken == 0. {
            let from = ink.axis.x(piece.newest).min(end - HOT_LEAST * k);
            let part = Part {
                piece: i,
                from: from.max(left).max(ink.from),
                to: end.min(ink.to),
                thick: 0.94,
                hangs: 0.,
                end,
            };
            let color = blend(look.river[0], look.hot, hot).opacity(ink.shown);
            ribbon(above.of(color), body, part, ink.swing);
        }
    }
    for (color, path) in colours.0.into_iter().chain(above.0) {
        sheet.add(path, color, Within::ALL);
    }
}

/// The end of a string of a work that ended without a merge.
fn hanging_end(path: &mut PathBuilder, body: &Body, piece: usize, from: f32) {
    let Room {
        top, bottom, scale, ..
    } = body.room;
    let (y, height) = body.at(piece, from);
    let deep = (5. + (piece * 7 % 4) as f32 * 3.) * scale;
    let deep = deep.min((bottom - top) * TORN_DEEP);
    let long = (16. + (piece * 5 % 3) as f32 * 5.) * scale;
    let long = long.min(body.end() - from + 6. * scale);
    let half = (TORN_THICK * scale).min((height * 0.6).max(1.)) / 2.;
    // A curve that leaves level and ends steeply.
    let points = (0..=6).map(|i| {
        let part = i as f32 / 6.;
        let along = 1.5 * part * (1. - part) + part * part;
        (
            from - 1. + long * along,
            y + height / 2. + deep * part * part,
        )
    });
    let upper = points.clone().map(|(x, y)| at(x, y - half));
    let lower = points.rev().map(|(x, y)| at(x, y + half));
    path.add_polygon(&upper.chain(lower).collect::<Vec<_>>(), true);
}

/// A part of one string.
#[derive(Clone, Copy)]
struct Part {
    piece: usize,
    from: f32,
    to: f32,
    /// In parts of its height.
    thick: f32,
    /// How far its end hangs, and where that is.
    hangs: f32,
    end: f32,
}

impl Part {
    /// Its upper and lower edge at one place.
    fn edges(&self, body: &Body, x: f32, swing: Option<&Swing>) -> (f32, f32) {
        let k = body.room.scale;
        let (top, height) = body.at(self.piece, x);
        let mut middle = top + height / 2.;
        if let Some(swing) = swing {
            middle += swing.at(x);
        }
        if self.hangs > 0. {
            // Each hangs a little differently, and always in the same way.
            let own = (self.piece % 6) as f32;
            middle += super::strokes::falls((self.end - x) / k, own) * self.hangs * k;
        }
        let half = (height * self.thick).max(height.min(HAIR)) / 2.;
        (middle - half, middle + half)
    }
}

/// Between two points of a string that swings or hangs, in pixels.
const PACE: f32 = 6.;
/// A point is left out when the string passes it as near as this.
const STRAIGHT_ENOUGH: f32 = 0.4;

fn ribbon(path: &mut PathBuilder, body: &Body, part: Part, swing: Option<&Swing>) {
    if part.to - part.from < 0.4 {
        return;
    }
    let mut xs = vec![part.from];
    xs.extend(body.bends(part.from, part.to));
    xs.push(part.to);
    let pace = PACE * body.room.scale;
    let bends_from = match (swing, part.hangs > 0.) {
        (Some(_), _) => part.from,
        (None, true) => part.from.max(part.to - SNAP_HANGS * body.room.scale),
        (None, false) => part.to,
    };
    let more = ((part.to - bends_from) / pace) as usize;
    if more > 0 {
        xs.extend((0..more).map(|i| part.to - (i + 1) as f32 * pace));
        xs.sort_by(f32::total_cmp);
    }
    let points = xs.into_iter().map(|x| {
        let (top, foot) = part.edges(body, x, swing);
        (x, top, foot)
    });
    let points = without_straight(points.collect());
    let upper = points.iter().map(|p| at(p.0, p.1));
    let lower = points.iter().rev().map(|p| at(p.0, p.2));
    path.add_polygon(&upper.chain(lower).collect::<Vec<_>>(), true);
}

/// Leaves out the points between others that lie on the straight line between these.
fn without_straight(points: Vec<(f32, f32, f32)>) -> Vec<(f32, f32, f32)> {
    let mut kept = vec![points[0]];
    let mut first = 0;
    for next in 2..points.len() {
        let (a, b) = (points[first], points[next]);
        let is_near = |p: &(f32, f32, f32)| {
            let part = (p.0 - a.0) / (b.0 - a.0).max(1e-3);
            let away = |from: f32, to: f32, y: f32| (mix(from, to, part) - y).abs();
            away(a.1, b.1, p.1) <= STRAIGHT_ENOUGH && away(a.2, b.2, p.2) <= STRAIGHT_ENOUGH
        };
        if !points[first + 1..next].iter().all(is_near) {
            first = next - 1;
            kept.push(points[first]);
        }
    }
    kept.push(points[points.len() - 1]);
    kept
}

/// A claim: upright pieces on a fixed grid, so that they do not crawl when time goes on.
fn dashes(path: &mut PathBuilder, body: &Body, part: Part, swing: Option<&Swing>) {
    let k = body.room.scale;
    let (dash, step) = (DASH_IN_ROW * k, (DASH_IN_ROW + DASH_GAP_IN_ROW) * k);
    let mut left = (part.from / step).floor() * step;
    while left < part.to {
        let (from, to) = (left.max(part.from), (left + dash).min(part.to));
        if to > from {
            let (top, foot) = part.edges(body, (from + to) / 2., swing);
            path.add_polygon(
                &[at(from, top), at(to, top), at(to, foot), at(from, foot)],
                true,
            );
        }
        left += step;
    }
}

#[cfg(test)]
mod tests {
    use super::super::body::thread;
    use super::*;

    #[test]
    fn the_strings_of_the_way_run_on_until_a_line_lives_again() {
        let gone = |id, born, died| Thread {
            stands: false,
            died,
            ..thread(id, born)
        };
        let replaced = [gone(1, 10., 50.), gone(2, 20., 50.), thread(3, 70.)];
        assert_eq!(lives_again(&replaced), Some(70.));
        let grown = [gone(1, 10., 50.), thread(2, 40.), thread(3, 70.)];
        assert_eq!(lives_again(&grown), Some(10.));
    }
}
