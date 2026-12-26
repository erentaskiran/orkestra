//! Goes through a script in the real window and says how long its frames took. Only in builds with
//! the feature `measure`, never in the packages. A line of the script, from ORK_STRINGS_SCRIPT:
//!
//!     at 19:23:34 | open 400 | all | day | dark | light | play 30 | see 600
//!     press shift-right  a key by hand; type words   into the field; click x   the same key by mouse
//!     wait 2             seconds
//!     swing 28800 6      zooms from the first depth to the second and back, all the time
//!     change             another work gets the room, all the time
//!     still              ends swing and change
//!     frames zoom 5      prints the frames of the next 5 seconds under a name
//!     picture a.png      with ORK_STRINGS_CAMERA, a program that takes the path
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::process::Command;
use std::time::{Duration, Instant};

use gpui_kit::{Context, FrameEvent, FrameTimingCollector, Keystroke, Window, set_trace_enabled};

use super::Strings;
use super::keys::Key;
use super::space::View;
use crate::format;

const TICK: Duration = Duration::from_millis(50);

pub fn run(window: &mut Window, cx: &mut Context<Strings>) {
    let Ok(script) = std::env::var("ORK_STRINGS_SCRIPT") else {
        return;
    };
    let begin = Instant::now();
    window.toggle_fullscreen();
    set_trace_enabled(true);
    cx.spawn_in(window, async move |this, cx| {
        let executor = cx.background_executor().clone();
        let sleep = |time| executor.timer(time);
        while !this.read_with(cx, |s, _| s.has_an_answer()).unwrap_or(true) {
            sleep(Duration::from_millis(1)).await;
        }
        let loaded = begin.elapsed().as_secs_f64() * 1e3;
        println!(
            "loaded after {loaded:.0} ms, {:.0} ms after the start of the program",
            age() * 1e3
        );
        let mut endless: Vec<String> = Vec::new();
        for line in script.split(['\n', ';']) {
            let words: Vec<&str> = line.split_whitespace().collect();
            let number = |i: usize| {
                words
                    .get(i)
                    .and_then(|w| w.parse::<f64>().ok())
                    .unwrap_or(0.)
            };
            let seconds = match words.first().copied() {
                Some("wait") => number(1),
                Some("frames") => number(2),
                Some("picture") => 0.,
                Some("still") => {
                    endless.clear();
                    0.
                }
                Some("swing" | "change") => {
                    endless = words.iter().map(|w| (*w).to_owned()).collect();
                    0.
                }
                Some("press") => {
                    let keys: Vec<String> = words.iter().skip(1).map(|w| (*w).to_owned()).collect();
                    cx.update(|window, cx| {
                        for key in keys {
                            let key = Keystroke::parse(key.leak()).expect("a key");
                            window.dispatch_keystroke(key, cx);
                        }
                    })
                    .ok();
                    0.
                }
                Some("type") => {
                    let text = line.trim_start().strip_prefix("type ");
                    let text = text.unwrap_or_default().to_owned();
                    cx.update(|window, cx| {
                        for letter in text.chars() {
                            let key = Keystroke {
                                key: letter.to_lowercase().to_string(),
                                key_char: Some(letter.to_string()),
                                ..Keystroke::default()
                            };
                            window.dispatch_keystroke(key, cx);
                        }
                    })
                    .ok();
                    0.
                }
                Some(word) => {
                    let word = word.to_owned();
                    let (text, number) = (words.get(1).map(|w| (*w).to_owned()), number(1));
                    this.update_in(cx, |s, window, cx| {
                        s.obey(&word, text.as_deref(), number, window, cx);
                        cx.notify();
                    })
                    .ok();
                    0.
                }
                None => 0.,
            };
            if words.first() == Some(&"picture") {
                let path = words.get(1).copied().unwrap_or("picture.png").to_owned();
                if let Ok(camera) = std::env::var("ORK_STRINGS_CAMERA") {
                    let shot = cx.background_executor().clone().spawn(async move {
                        Command::new(camera).arg(path).status().ok();
                    });
                    shot.await;
                }
            }
            let mut frames = FrameTimingCollector::new();
            PARTS.take();
            let (start, cpu) = (Instant::now(), processor());
            let mut turn = 0;
            while start.elapsed().as_secs_f64() < seconds {
                sleep(TICK).await;
                turn += 1;
                if let Some(what) = endless.first().filter(|_| turn % 14 == 1) {
                    let part = endless.get(1 + turn / 14 % 2);
                    let part = part.and_then(|w| w.parse().ok()).unwrap_or(0.);
                    let what = if what == "swing" { "see" } else { "next" };
                    this.update_in(cx, |s, window, cx| {
                        s.obey(what, None, part, window, cx);
                        cx.notify();
                    })
                    .ok();
                }
            }
            if words.first() == Some(&"frames") {
                let cpu = (processor() - cpu) / start.elapsed().as_secs_f64() * 100.;
                let name = words.get(1).copied().unwrap_or_default();
                tell(name, frames.collect_unseen(), start.elapsed(), cpu);
            }
        }
        cx.update(|_, cx| cx.quit()).ok();
    })
    .detach();
}

fn tell(name: &str, events: Vec<FrameEvent>, time: Duration, cpu: f64) {
    let (mut drawn, mut shown, mut gaps) = (Vec::new(), Vec::new(), Vec::new());
    let mut last: Option<Instant> = None;
    for event in events {
        match event {
            FrameEvent::Draw(draw) => drawn.push(draw.draw_duration()),
            FrameEvent::Present(present) => {
                shown.push(present.present_duration());
                gaps.extend(last.map(|l| present.present_end - l));
                last = Some(present.present_end);
            }
        }
    }
    let fps = shown.len() as f64 / time.as_secs_f64();
    println!(
        "{name}: {fps:.1} fps | draw {} | present {} | gap {} ms (p50/p99/most) | cpu {cpu:.0} % | {} MB",
        spread(&mut drawn),
        spread(&mut shown),
        spread(&mut gaps),
        memory()
    );
    for (part, mut times) in PARTS.take() {
        println!(
            "    {part}: {} times, {} ms",
            times.len(),
            spread(&mut times)
        );
    }
}

thread_local! {
    /// What the parts of a frame took, by their names.
    static PARTS: RefCell<BTreeMap<&'static str, Vec<Duration>>> = const { RefCell::new(BTreeMap::new()) };
}

/// Takes the time of a part of the frame, until it is dropped.
pub struct Watch(&'static str, Instant);

impl Watch {
    pub fn start(name: &'static str) -> Self {
        Self(name, Instant::now())
    }
}

impl Drop for Watch {
    fn drop(&mut self) {
        let time = self.1.elapsed();
        PARTS.with_borrow_mut(|parts| parts.entry(self.0).or_default().push(time));
    }
}

fn spread(times: &mut [Duration]) -> String {
    times.sort();
    let at = |part: f64| {
        let time = times.get((times.len().saturating_sub(1) as f64 * part) as usize);
        time.map_or(0., |t| t.as_secs_f64() * 1e3)
    };
    format!("{:.2}/{:.2}/{:.2}", at(0.5), at(0.99), at(1.))
}

/// Seconds since this program was started.
fn age() -> f64 {
    let read = |path| std::fs::read_to_string(path).unwrap_or_default();
    let (stat, uptime) = (read("/proc/self/stat"), read("/proc/uptime"));
    let started = stat
        .rsplit(')')
        .next()
        .and_then(|s| s.split_whitespace().nth(19));
    let started = started.and_then(|s| s.parse::<f64>().ok()).unwrap_or(0.) / 100.;
    let now = uptime
        .split_whitespace()
        .next()
        .and_then(|s| s.parse::<f64>().ok());
    now.unwrap_or(0.) - started
}

/// Seconds of processor time so far.
fn processor() -> f64 {
    let stat = std::fs::read_to_string("/proc/self/stat").unwrap_or_default();
    let fields = stat
        .rsplit(')')
        .next()
        .unwrap_or_default()
        .split_whitespace();
    let ticks: f64 = fields
        .skip(11)
        .take(2)
        .filter_map(|f| f.parse::<f64>().ok())
        .sum();
    ticks / 100.
}

fn memory() -> u64 {
    let status = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
    let line = status.lines().find(|l| l.starts_with("VmRSS"));
    let size = line.and_then(|l| l.split_whitespace().nth(1)?.parse::<u64>().ok());
    size.unwrap_or(0) / 1024
}

/// Seconds after midnight of "19:23:34".
pub fn seconds_of_day(clock: &str) -> f64 {
    let parts = clock.split(':').map(|p| p.parse::<f64>().unwrap_or(0.));
    parts
        .zip([3600., 60., 1.])
        .map(|(part, unit)| part * unit)
        .sum()
}

impl Strings {
    fn obey(
        &mut self,
        word: &str,
        text: Option<&str>,
        number: f64,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        match word {
            "at" => {
                let clock = seconds_of_day(text.unwrap_or_default());
                self.go_to(format::midnight(self.now(), 0) + clock);
            }
            "open" => self.view(View::One(number as u32)),
            "all" => self.view(View::All),
            "day" => self.view(View::Day),
            "weeks" => self.view(View::Weeks),
            "dark" | "light" => self.color(word == "dark", window, cx),
            "click" => {
                let key = text.and_then(|sign| Key::ALL.into_iter().find(|k| k.sign() == sign));
                match key.and_then(|key| self.place_of(key)) {
                    Some(place) => self.click_at(place, window, cx),
                    None => println!("not drawn: {text:?}"),
                }
            }
            "play" => self.play(number),
            "away" => {
                let left = self.now() - number;
                self.come_back(left, true, cx);
            }
            "see" => self.zoom_to(number),
            "next" => self.take_turns(),
            word => println!("no such word: {word}"),
        }
    }
}
