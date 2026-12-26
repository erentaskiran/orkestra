//! A question of a work: what it asks for and what a yes gives it, from what ork says about its stop.
use super::keys::DIGITS;
use super::model::Time;
use super::source::NEVER;
use crate::format;
use crate::model::{Choice, Kind, May, Span, Stop, Thing, Want};

/// One question of a work: each of its stops is one.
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
    pub told: Told,
}

/// The words of a question, and what it asks for.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Told {
    /// As in "L399 wants one more file".
    pub wants: String,
    pub why: String,
    pub file: Option<Extract>,
    pub money: Option<Money>,
    /// The questions of this stop, when each has answers to choose from.
    pub choices: Vec<Decision>,
    /// What happens after a yes.
    pub yes: String,
    /// The words of the command of ork that makes the yes true.
    pub command: Vec<String>,
}

/// One of the questions of a stop, with its answers.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Decision {
    pub question: String,
    pub choice: Choice,
}

/// The place in a file that the work wants to change.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Extract {
    pub path: String,
    /// Each with its sign: "+" for a line that it wants, "-" for one that goes. Empty when it wants
    /// the whole file.
    pub rows: Vec<(char, String)>,
}

#[derive(Clone, Copy, Debug, PartialEq, Default)]
pub struct Money {
    pub spent: u32,
    /// Dollars that one yes gives.
    pub step: u32,
}

/// What happens after a no.
pub const NO: &str = "The work ends. Its branch stays, nothing is merged.";

/// The questions of a work: one for each stop. Of the older ones ork does not keep the words.
pub fn asks(work: u32, spans: &[Span], stop: Option<&Stop>) -> Vec<Ask> {
    let spent: f64 = spans.iter().map(|s| s.usd).sum();
    let stops = spans.iter().filter(|s| s.kind == Kind::You);
    let ask = |(number, span): (usize, &Span)| {
        let stop = stop.filter(|_| span.end.is_none());
        Ask {
            id: AskId {
                work,
                number: number as u32,
            },
            from: span.start,
            until: span.end.unwrap_or(NEVER),
            told: stop.map_or_else(|| Told::plain(None), |s| Told::of(work, s, spent)),
        }
    };
    stops.enumerate().map(ask).collect()
}

/// None of them when one question is open or has more answers than there are keys: his words then have
/// to answer all.
fn decisions(stop: &Stop) -> Vec<Decision> {
    let choices = stop.choices.iter().flatten();
    let all = stop.questions.iter().zip(choices);
    let all: Vec<Decision> = all
        .filter(|(_, choice)| (1..=DIGITS).contains(&choice.answers.len()))
        .map(|(question, choice)| Decision {
            question: question.clone(),
            choice: choice.clone(),
        })
        .collect();
    let has_all = stop.asks && all.len() == stop.questions.len();
    if has_all { all } else { Vec::new() }
}

/// A question in one text, with its answers.
fn with_answers(question: &str, choice: Option<&Choice>) -> String {
    let answers = choice.into_iter().flat_map(|c| &c.answers).enumerate();
    let answers = answers.map(|(i, answer)| {
        let cost = answer.cost.iter().map(|cost| format!(" {cost}"));
        format!(" ({}) {}{}", i + 1, answer.text, cost.collect::<String>())
    });
    question.to_owned() + &answers.collect::<String>()
}

impl Told {
    /// A question of which only the words of ork are known.
    fn plain(stop: Option<&Stop>) -> Self {
        let asks = stop.is_none_or(|s| s.asks);
        let why = stop.map(|s| match s.questions.as_slice() {
            [] if s.detail.is_empty() => s.words.clone(),
            [] => format!("{} {}", s.words, s.detail),
            questions => {
                let answers = |place: usize| s.choices.get(place).and_then(Option::as_ref);
                let words = questions.iter().enumerate();
                let words = words.map(|(i, words)| with_answers(words, answers(i)));
                words.collect::<Vec<_>>().join(" ")
            }
        });
        let choices = stop.map(decisions).unwrap_or_default();
        let wants = match (asks, choices.is_empty()) {
            (true, true) => "an answer",
            (true, false) => "a decision",
            (false, _) => "help",
        };
        Self {
            wants: wants.into(),
            why: why.unwrap_or_else(|| "ork did not keep the words of this question.".into()),
            yes: if choices.is_empty() {
                ""
            } else {
                "It goes on with this answer."
            }
            .into(),
            choices,
            ..Self::default()
        }
    }

    /// The answer in words, when he has chosen one for each question.
    pub fn decided(&self, picks: &[usize]) -> Option<String> {
        if picks.len() != self.choices.len() {
            return None;
        }
        let all = self.choices.iter().zip(picks);
        let lines = all.map(|(decision, pick)| {
            let answer = &decision.choice.answers[*pick].text;
            match self.choices.len() {
                1 => answer.clone(),
                _ => format!("{}\n{answer}", decision.question),
            }
        });
        Some(lines.collect::<Vec<_>>().join("\n\n"))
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

    fn stop_that_wants(wants: Vec<Want>, command: Option<&str>) -> Stop {
        Stop {
            asks: false,
            brief: String::new(),
            words: "It stopped.".into(),
            detail: String::new(),
            questions: Vec::new(),
            choices: Vec::new(),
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
    fn each_stop_is_a_question_in_the_words_of_ork() {
        let stop = Stop {
            asks: true,
            brief: String::new(),
            words: "It asks.".into(),
            detail: String::new(),
            questions: vec!["May films stand here?".into()],
            choices: Vec::new(),
            wants: Vec::new(),
            command: None,
        };
        let spans = [stop_at(5., Some(9.)), stop_at(50., None)];
        let asks = asks(3, &spans, Some(&stop));
        assert_eq!(asks.len(), 2);
        assert_eq!(asks[1].told.why, "May films stand here?");
        assert!(asks[0].told.why.contains("did not keep"));
        assert_eq!((asks[1].id.number, asks[1].until), (1, NEVER));
        assert!(asks[1].told.file.is_none());
    }

    #[test]
    fn a_question_with_answers_is_a_decision() {
        let choice = |texts: [&str; 2]| Choice {
            answers: texts
                .map(|text| crate::model::Answer {
                    text: text.into(),
                    cost: Some("Costs a day.".into()),
                })
                .into(),
            advised: Some(1),
            why: None,
        };
        let stop = |choices| Stop {
            asks: true,
            brief: String::new(),
            words: String::new(),
            detail: String::new(),
            questions: vec!["Where?".into(), "When?".into()],
            choices,
            wants: Vec::new(),
            command: None,
        };
        let both = [["Here.", "There."], ["Now.", "Later."]].map(|c| Some(choice(c)));
        let told = Told::of(3, &stop(both.clone().into()), 0.);
        assert_eq!((&*told.wants, told.choices.len()), ("a decision", 2));
        assert_eq!(told.decided(&[1]), None);
        let words = told.decided(&[1, 0]);
        assert_eq!(words.as_deref(), Some("Where?\nThere.\n\nWhen?\nNow."));

        // With an open question beside it only words can answer, and he still reads the answers.
        let told = Told::of(3, &stop(vec![both[0].clone(), None]), 0.);
        assert!(told.choices.is_empty() && told.wants == "an answer");
        let mut many = both.clone();
        let answers = &mut many[0].as_mut().unwrap().answers;
        answers.resize(DIGITS + 1, answers[0].clone());
        let told_many = Told::of(3, &stop(many.into()), 0.);
        assert!(told_many.choices.is_empty() && told_many.wants == "an answer");
        assert!(told_many.why.contains(&format!("({}) Here.", DIGITS + 1)));
        assert_eq!(
            told.why,
            "Where? (1) Here. Costs a day. (2) There. Costs a day. When?"
        );
    }
}
