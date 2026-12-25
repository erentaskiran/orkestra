use crate::model::Minute;

pub fn clock(at: Minute) -> String {
    let at = at.floor() as i64;
    format!("{:02}:{:02}", at / 60 % 24, at % 60)
}

/// "38 min" or "1 h 05". Rounds down, like a clock does.
pub fn span(length: Minute) -> String {
    let m = length.max(0.) as i64;
    match m {
        0 => "under 1 min".into(),
        1..60 => format!("{m} min"),
        _ => format!("{} h {:02}", m / 60, m % 60),
    }
}

/// "14:07" for something that grows while one looks at it.
pub fn ticking(length: Minute) -> String {
    let s = (length.max(0.) * 60.) as i64;
    match s {
        0..3600 => format!("{}:{:02}", s / 60, s % 60),
        _ => format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60),
    }
}

pub fn money(dollars: f64) -> String {
    format!("${dollars:.2}")
}

/// Work that has cost nothing yet shows no price.
pub fn money_or_blank(dollars: f64) -> String {
    if dollars > 0. {
        money(dollars)
    } else {
        String::new()
    }
}

pub fn count(n: usize, one: &str, many: &str) -> String {
    format!("{n} {}", if n == 1 { one } else { many })
}

pub fn nth(n: usize) -> &'static str {
    ["first", "second", "third", "fourth", "fifth"]
        .get(n.saturating_sub(1))
        .copied()
        .unwrap_or("another")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lengths_read_like_a_person_says_them() {
        assert_eq!(span(0.4), "under 1 min");
        assert_eq!(span(38.9), "38 min");
        assert_eq!(span(65.), "1 h 05");
        assert_eq!(ticking(14.5), "14:30");
        assert_eq!(ticking(61.), "1:01:00");
    }

    #[test]
    fn clock_wraps_at_midnight() {
        assert_eq!(clock(924.7), "15:24");
        assert_eq!(clock(1440.), "00:00");
    }
}
