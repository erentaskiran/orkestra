//! A time that the user types: four digits and a day, checked against what ork knows.
use super::model::Time;
use crate::format;

#[derive(PartialEq, Debug)]
pub struct Typed {
    pub at: Time,
    pub note: Option<String>,
}

/// `back` counts the days before that of `end`, and `here` is the time that stands on the line.
pub fn typed(digits: &str, back: i32, start: Time, end: Time, here: Time) -> Result<Typed, String> {
    let day = format::midnight(end, back);
    typed_on(digits, start, end, here, |hour, minute| {
        format::times_of(day, hour, minute)
    })
}

fn typed_on(
    digits: &str,
    start: Time,
    end: Time,
    here: Time,
    times: impl Fn(u32, u32) -> Vec<Time>,
) -> Result<Typed, String> {
    let number: u32 = digits.parse().unwrap_or(9999);
    let (hour, minute) = (number / 100, number % 100);
    let clock = format!("{hour:02}:{minute:02}");
    if hour > 23 || minute > 59 {
        return Err(format!("There is no {clock}."));
    }
    let times = times(hour, minute);
    let (Some(&first), Some(&last)) = (times.first(), times.last()) else {
        return Err(format!(
            "There is no {clock} on this day: the clocks went forward."
        ));
    };
    if first > end {
        return Err(format!("{clock} is still to come. ↑ is the day before."));
    }
    if last < start {
        return Err(format!("ork knows nothing before {}.", moment(start, end)));
    }
    if first == last {
        return Ok(Typed {
            at: first,
            note: None,
        });
    }
    // Whoever stands at the first one and types it again wants the other one.
    Ok(match (here - first).abs() < 60. && last <= end {
        true => Typed {
            at: last,
            note: Some(format!("This is the second {clock} of that night.")),
        },
        false => Typed {
            at: first,
            note: Some(format!(
                "{clock} came twice that night. This is the first. Type it again for the second."
            )),
        },
    })
}

/// "18:04" today, else with its day.
pub fn moment(at: Time, now: Time) -> String {
    format::moment(at, now)
}

#[cfg(test)]
mod tests {
    use super::*;

    const DAY: Time = 100_000.;

    fn times(hour: u32, minute: u32) -> Vec<Time> {
        let at = DAY + Time::from(hour * 3600 + minute * 60);
        match hour {
            2 => vec![at, at + 3600.],
            3 => Vec::new(),
            _ => vec![at],
        }
    }

    fn go(digits: &str, here: Time) -> Result<Typed, String> {
        typed_on(digits, DAY + 3600., DAY + 72000., here, times)
    }

    #[test]
    fn a_wrong_time_says_why() {
        assert_eq!(go("2575", 0.), Err("There is no 25:75.".into()));
        assert!(go("2130", 0.).unwrap_err().contains("still to come"));
        assert!(go("0010", 0.).unwrap_err().contains("knows nothing before"));
        assert!(go("0330", 0.).unwrap_err().contains("clocks went forward"));
        assert_eq!(
            go("1942", 0.),
            Ok(Typed {
                at: DAY + 70920.,
                note: None
            })
        );
    }

    #[test]
    fn an_hour_that_came_twice_can_be_reached_twice() {
        let first = go("0230", 0.).unwrap();
        assert_eq!(first.at, DAY + 9000.);
        assert!(first.note.unwrap().contains("twice"));
        let second = go("0230", first.at).unwrap();
        assert_eq!(second.at, DAY + 12600.);
        assert_eq!(go("0230", second.at).unwrap().at, first.at);
    }
}
