use jiff::tz::TimeZone;
use jiff::{Timestamp, ToSpan, ZonedDateTime};
use std::sync::LazyLock;

use crate::model::Time;

static ZONE: LazyLock<TimeZone> = LazyLock::new(TimeZone::system);

fn local(at: Time, zone: &TimeZone) -> ZonedDateTime {
    let at = Timestamp::from_second(at as i64).unwrap_or_default();
    at.to_zoned_datetime(zone.clone())
}

/// The midnight before `at`, `days` further back.
pub fn midnight(at: Time, days: i32) -> Time {
    midnight_in(at, days, &ZONE)
}

fn midnight_in(at: Time, days: i32, zone: &TimeZone) -> Time {
    let day = local(at, zone);
    let start = day.checked_sub(days.days()).unwrap_or(day).start_of_day();
    start.map_or(at, |z| z.timestamp().as_second() as f64)
}

/// Seconds between local time and the time of the epoch.
pub fn offset(at: Time) -> i64 {
    local(at, &ZONE).offset().seconds() as i64
}

pub fn clock(at: Time) -> String {
    local(at, &ZONE).strftime("%H:%M").to_string()
}

/// "25 Dec 2026"
pub fn date(at: Time) -> String {
    local(at, &ZONE).strftime("%-d %b %Y").to_string()
}

/// A mark of the axis: the hour, or the day where a day begins.
pub fn tick(at: Time) -> String {
    let t = local(at, &ZONE);
    let midnight = (t.hour(), t.minute()) == (0, 0);
    let shape = if midnight { "%a %-d" } else { "%H:%M" };
    t.strftime(shape).to_string()
}

/// "11:23" today, else with its day.
pub fn moment(at: Time, now: Time) -> String {
    moment_in(at, now, &ZONE)
}

fn moment_in(at: Time, now: Time, zone: &TimeZone) -> String {
    let t = local(at, zone);
    let shape = if at >= midnight_in(now, 0, zone) {
        "%H:%M"
    } else if at >= midnight_in(now, 1, zone) {
        "yesterday %H:%M"
    } else if at >= midnight_in(now, 6, zone) {
        "%a %H:%M"
    } else {
        "%-d %b %H:%M"
    };
    t.strftime(shape).to_string()
}

/// "38 min", "1 h 05" or "2 d 4 h". Rounds down, like a clock does.
pub fn span(length: Time) -> String {
    let m = (length.max(0.) / 60.) as i64;
    match m {
        0 => "under 1 min".into(),
        1..60 => format!("{m} min"),
        60..2880 => format!("{} h {:02}", m / 60, m % 60),
        _ => format!("{} d {} h", m / 1440, m / 60 % 24),
    }
}

/// "14:07" for something that grows while one looks at it.
pub fn ticking(length: Time) -> String {
    let s = length.max(0.) as i64;
    match s {
        0..3600 => format!("{}:{:02}", s / 60, s % 60),
        3600..172800 => format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60),
        _ => span(length),
    }
}

pub fn money(dollars: f64) -> String {
    format!("${dollars:.2}")
}

/// "$5" or "$0.50": a limit that somebody set.
pub fn limit(dollars: f64) -> String {
    match dollars.fract() == 0. {
        true => format!("${dollars:.0}"),
        false => money(dollars),
    }
}

/// Work that has cost nothing yet shows no price.
pub fn money_or_blank(dollars: f64) -> String {
    if dollars >= 0.005 {
        money(dollars)
    } else {
        String::new()
    }
}

pub fn count(n: usize, one: &str, many: &str) -> String {
    format!("{n} {}", if n == 1 { one } else { many })
}

/// At most the first `most` letters, up to the end of a word, and whether something is missing.
pub fn cut(text: &str, most: usize) -> (String, bool) {
    let Some((at, _)) = text.char_indices().nth(most) else {
        return (text.to_string(), false);
    };
    let head = &text[..at];
    let word = head.rfind(char::is_whitespace).filter(|end| end * 2 > at);
    (format!("{}…", head[..word.unwrap_or(at)].trim_end()), true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lengths_read_like_a_person_says_them() {
        assert_eq!(span(24.), "under 1 min");
        assert_eq!(span(38.9 * 60.), "38 min");
        assert_eq!(span(65. * 60.), "1 h 05");
        assert_eq!(span(52. * 3600.), "2 d 4 h");
        assert_eq!(span(-5.), "under 1 min");
        assert_eq!(ticking(870.), "14:30");
        assert_eq!(ticking(3660.), "1:01:00");
    }

    #[test]
    fn a_moment_names_its_day_when_it_is_not_today() {
        let zone = TimeZone::fixed(jiff::tz::offset(3));
        let now = 1798186980.;
        let ago = |h: f64| moment_in(now - h * 3600., now, &zone);
        assert_eq!(ago(1.), "10:23");
        assert_eq!(ago(15.), "yesterday 20:23");
        assert_eq!(ago(48.), "Wed 11:23");
        assert_eq!(ago(24. * 10.), "15 Dec 11:23");
        assert_eq!(midnight_in(now, 0, &zone), 1798146000.);
        assert_eq!(midnight_in(now, 1, &zone), 1798146000. - 86400.);
    }

    #[test]
    fn a_cut_keeps_letters_whole() {
        assert_eq!(cut("çöğü", 9), ("çöğü".into(), false));
        assert_eq!(cut("çöğü", 2), ("çö…".into(), true));
        assert_eq!(cut("one two three", 9).0, "one two…");
    }

    #[test]
    fn no_price_for_nothing() {
        assert_eq!(money_or_blank(0.), "");
        assert_eq!(money_or_blank(0.742), "$0.74");
    }
}
