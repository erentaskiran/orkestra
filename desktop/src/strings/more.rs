//! What the window needs and ork does not say yet, from the file `more.json` beside recorded works:
//! what exactly a question asks for and why a work ended. Without
//! it the window says less, and never guesses.
use std::collections::HashMap;

use serde::Deserialize;

use super::model::Time;
use super::source::NEVER;
use super::trouble::Trouble;
use crate::format;
use crate::model::{Kind, May, Span, Stop, Thing, Want};

/// One question of a work. A work can have several at the same time.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub struct AskId {
    pub work: u32,
    pub number: u32,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Ask {
    pub id: AskId,
    pub from: Time,
    pub until: Time,
    /// The place in the stack. None comes after all others, the oldest first.
    pub rank: Option<u32>,
    pub told: Told,
}

/// The words of a question, and what it asks for.
#[derive(Deserialize, Clone, Debug, PartialEq, Default)]
#[serde(default)]
pub struct Told {
    /// As in "L399 wants one more file".
    pub wants: String,
    pub why: String,
    /// Why it stands at this place of the stack.
    pub first: Option<String>,
    pub file: Option<Extract>,
    pub money: Option<Money>,
    /// Answers to choose from, each with what follows from it.
    pub choice: Vec<(String, String)>,
    /// What happens after a yes, after a no, and after a yes for all works.
    pub yes: String,
    pub no: String,
    pub all: Option<String>,
    /// A no ends the work.
    pub ends: bool,
    pub tries: Vec<Try>,
    /// Other works that met the same: name, when, and what it cost them.
    pub met: Vec<(String, String, String)>,
    /// The words of the command of ork that makes the yes true.
    #[serde(skip)]
    pub command: Vec<String>,
}

/// The place in a file that the work wants to change.
#[derive(Deserialize, Clone, Debug, PartialEq, Default)]
pub struct Extract {
    pub path: String,
    /// Each with its sign: "+" for a line that it wants, "-" for one that goes, else a space. Empty
    /// when it wants the whole file.
    pub rows: Vec<(char, String)>,
}

#[derive(Deserialize, Clone, Copy, Debug, PartialEq, Default)]
pub struct Money {
    pub spent: u32,
    /// Dollars that one yes gives.
    pub step: u32,
}

#[derive(Deserialize, Clone, Debug, PartialEq, Default)]
pub struct Try {
    pub at: String,
    pub what: String,
    pub stopped: String,
    pub usd: f64,
}

#[derive(Deserialize, Clone, Debug, PartialEq, Default)]
pub struct Ending {
    pub why: String,
    /// The tests that failed at its end.
    #[serde(default)]
    pub red: Vec<String>,
    /// How many more of them have no name here.
    #[serde(default)]
    pub red_more: u32,
}

#[derive(Deserialize)]
struct Asked {
    #[serde(rename = "loop")]
    work: u32,
    /// The start of the stop that it belongs to.
    from: Time,
    #[serde(flatten)]
    told: Told,
}

#[derive(Deserialize, Default)]
#[serde(default)]
pub struct More {
    asks: Vec<Asked>,
    ends: HashMap<u32, Ending>,
    trouble: Vec<Trouble>,
}

impl More {
    /// What stops the works, the worst first.
    pub fn troubles(&self) -> Vec<Trouble> {
        self.trouble.clone()
    }

    pub fn ending(&self, work: u32) -> Option<Ending> {
        self.ends.get(&work).cloned()
    }

    /// The questions of a work: one for each stop, or as many as are told here.
    pub fn asks(&self, work: u32, spans: &[Span], stop: Option<&Stop>) -> Vec<Ask> {
        let spent: f64 = spans.iter().map(|s| s.usd).sum();
        let mut asks = Vec::new();
        for span in spans.iter().filter(|s| s.kind == Kind::You) {
            let mut add = |rank, told| {
                asks.push(Ask {
                    id: AskId {
                        work,
                        number: asks.len() as u32,
                    },
                    from: span.start,
                    until: span.end.unwrap_or(NEVER),
                    rank,
                    told,
                });
            };
            let told = self.asks.iter().enumerate();
            let mut told = told
                .filter(|(_, a)| a.work == work && a.from == span.start)
                .peekable();
            if told.peek().is_none() {
                let stop = stop.filter(|_| span.end.is_none());
                add(
                    None,
                    stop.map_or_else(|| Told::plain(None), |s| Told::of(work, s, spent)),
                );
            }
            for (rank, asked) in told {
                add(Some(rank as u32), asked.told.clone());
            }
        }
        asks
    }
}

impl Told {
    /// A question of which only the words of ork are known.
    fn plain(stop: Option<&Stop>) -> Self {
        let asks = stop.is_none_or(|s| s.asks);
        let why = stop.map(|s| match s.questions.as_slice() {
            [] if s.detail.is_empty() => s.words.clone(),
            [] => format!("{} {}", s.words, s.detail),
            questions => questions.join(" "),
        });
        Self {
            wants: if asks { "an answer" } else { "help" }.into(),
            why: why.unwrap_or_else(|| "ork did not keep the words of this question.".into()),
            no: "The work ends. Its branch stays, nothing is merged.".into(),
            ends: true,
            ..Self::default()
        }
    }

    /// A question with what ork says that it needs, as far as one answer can give it.
    fn of(work: u32, stop: &Stop, spent: f64) -> Self {
        let mut told = Self::plain(Some(stop));
        let never = stop.wants.iter().filter(|w| w.may == May::Never);
        for path in never.filter_map(|w| w.thing.file()) {
            told.why += &format!(" Nobody can let it change {path}: this file is protected.");
        }
        let allowed: Vec<&Want> = stop.wants.iter().filter(|w| w.may == May::Allow).collect();
        let files: Vec<&str> = allowed.iter().filter_map(|w| w.thing.file()).collect();
        let usd = allowed.iter().find_map(|w| match w.thing {
            Thing::Usd(usd) => Some(usd),
            _ => None,
        });
        // With a change that ork can show, he lets in these lines and no others.
        if let ([want], [path]) = (&allowed[..], &files[..])
            && let Some(change) = &want.change
        {
            let signed = |sign, lines: &[String]| -> Vec<(char, String)> {
                lines.iter().map(|l| (sign, l.clone())).collect()
            };
            let mut rows = signed('-', &change.before);
            rows.extend(signed('+', &change.after));
            told.wants = format!("to change {path}");
            told.yes =
                "It goes on with exactly these lines. The rest of the file stays closed.".into();
            told.command = change.command.clone();
            told.file = Some(Extract {
                path: (*path).into(),
                rows,
            });
            return told;
        }
        let Some(command) = &stop.command else {
            // Nothing stands in its way any more, so a yes is all that it needs.
            if !stop.asks && stop.wants.is_empty() {
                let words = ["ork", "loop", "resume"].map(Into::into);
                told.command = words.into_iter().chain([format!("L{work}")]).collect();
                told.yes = "It tries again from where it stands.".into();
            }
            return told;
        };
        told.command = command.clone();
        if !files.is_empty() {
            told.wants = match files[..] {
                [_] => "one more file".into(),
                _ => format!("{} more files", files.len()),
            };
            let more = usd.map(|usd| format!(" and may spend {} in all", format::money(usd)));
            told.yes = format!(
                "It goes on and may change {}{}.",
                files.join(", "),
                more.unwrap_or_default()
            );
            told.file = Some(Extract {
                path: files.join(", "),
                rows: Vec::new(),
            });
        } else if let Some(usd) = usd {
            let spent = spent.round() as u32;
            told.wants = "more money".into();
            told.yes = "It goes on from where it stands.".into();
            told.money = Some(Money {
                spent,
                step: (usd.ceil() as u32).saturating_sub(spent).max(1),
            });
        } else {
            told.wants = "more tries".into();
            told.yes = "It gets one more try.".into();
        }
        told
    }

    /// One yes is an answer, without a thing to look at.
    pub fn can_go_on(&self) -> bool {
        !self.command.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stop_at(start: Time, end: Option<Time>) -> Span {
        Span {
            kind: Kind::You,
            round: 1,
            start,
            end,
            usd: 0.,
            failed: false,
            why: None,
        }
    }

    #[test]
    fn one_stop_can_have_two_questions() {
        let more: More = serde_json::from_str(
            r#"{"asks":[
                {"loop":399,"from":50,"wants":"one more file","why":"w","file":{"path":"a.py","rows":[[" ","x"],["+","y"]]}},
                {"loop":7,"from":50,"wants":"money","money":{"spent":20,"step":4}},
                {"loop":399,"from":50,"wants":"a decision","choice":[["The settings","As today."]]}],
              "ends":{"7":{"why":"No money."}}}"#,
        )
        .unwrap();
        let asks = more.asks(399, &[stop_at(50., None)], None);
        let ids: Vec<_> = asks.iter().map(|a| (a.id.number, a.rank)).collect();
        assert_eq!(ids, [(0, Some(0)), (1, Some(2))]);
        assert_eq!(asks[0].told.file.as_ref().unwrap().rows[1].0, '+');
        assert_eq!(asks[1].until, NEVER);
        assert_eq!(more.ending(7).unwrap().why, "No money.");
        assert_eq!(more.ending(399), None);
    }

    fn stop_that_wants(wants: Vec<Want>, command: Option<&str>) -> Stop {
        Stop {
            asks: false,
            brief: String::new(),
            words: "It stopped.".into(),
            detail: String::new(),
            questions: Vec::new(),
            wants,
            command: command.map(|c| c.split(' ').map(Into::into).collect()),
        }
    }

    fn want(thing: Thing, may: May) -> Want {
        Want {
            thing,
            may,
            claimed: false,
            change: None,
        }
    }

    #[test]
    fn a_change_that_ork_can_show_is_all_that_is_let_in() {
        let mut one = want(Thing::File("a.py".into()), May::Allow);
        one.change = Some(crate::model::Change {
            before: vec!["old".into()],
            after: vec!["new".into(), "newer".into()],
            command: vec!["--allow-change".into()],
        });
        let told = Told::of(7, &stop_that_wants(vec![one], Some("--allow-file")), 0.);
        let signs: String = told.file.unwrap().rows.iter().map(|r| r.0).collect();
        assert_eq!(signs, "-++");
        assert_eq!(told.command, ["--allow-change"]);
    }

    #[test]
    fn a_stop_without_a_command_gets_no_yes() {
        let file = |may| want(Thing::File("a.py".into()), may);
        let told = Told::of(7, &stop_that_wants(vec![file(May::Never)], None), 0.);
        assert!(!told.can_go_on() && told.file.is_none());
        assert!(told.why.contains("Nobody can let it change a.py"));
        let two = vec![file(May::Allow), want(Thing::Usd(24.), May::Allow)];
        let told = Told::of(7, &stop_that_wants(two, Some("both")), 19.6);
        assert!(told.yes.contains("change a.py and may spend $24.00"));
        let money = vec![want(Thing::Usd(24.), May::Allow)];
        let told = Told::of(7, &stop_that_wants(money, Some("more")), 19.6);
        assert_eq!(told.money, Some(Money { spent: 20, step: 4 }));
        let told = Told::of(7, &stop_that_wants(vec![], None), 0.);
        assert_eq!(told.command.join(" "), "ork loop resume L7");
    }

    #[test]
    fn without_more_only_the_words_of_ork_are_shown() {
        let stop = Stop {
            asks: true,
            brief: String::new(),
            words: "It asks.".into(),
            detail: String::new(),
            questions: vec!["May films stand here?".into()],
            wants: Vec::new(),
            command: None,
        };
        let spans = [stop_at(5., Some(9.)), stop_at(50., None)];
        let asks = More::default().asks(3, &spans, Some(&stop));
        assert_eq!(asks.len(), 2);
        assert_eq!(asks[1].told.why, "May films stand here?");
        assert!(asks[0].told.why.contains("did not keep"));
        assert!(asks[1].told.file.is_none() && asks[1].told.choice.is_empty());
    }
}
