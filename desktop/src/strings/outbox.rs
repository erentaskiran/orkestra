//! What the user has decided, as commands of ork, sent one after the other.
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::thread;
use std::time::Duration;

use super::brake::Notch;
use super::hand::{Can, Give, Order, Ready, Way};
use super::model::{Model, Work};
use super::more::{Ask, AskId};
use super::new_work::Stands;
use super::source::NEVER;
use super::trouble::Sort;
use crate::ork::{self, Call, Trouble};
use crate::wire::{self, End, Waiting};

/// ork did not do it, and says why. None is for all works.
#[derive(Clone, PartialEq, Debug)]
pub struct Refusal {
    pub work: Option<u32>,
    pub why: String,
}

/// What came of an order.
#[derive(Clone, PartialEq, Debug)]
pub enum Reply {
    Refused(Refusal),
    /// The agent of this work waits for this command.
    Waits(u32, Waiting),
    /// An issue of this job would stand here.
    Stands(String, Stands),
    /// ork has made a work of what was new here.
    Began(u32, Option<u32>),
}

struct Letter {
    work: Option<u32>,
    calls: Vec<Call>,
    then: Then,
}

/// What the answer of ork is good for.
enum Then {
    /// Only whether it did it.
    Nothing,
    Waits,
    Stands(String),
    Began(u32),
}

pub struct Outbox {
    letters: Sender<Letter>,
    /// Says nothing, and is gone when all letters are delivered.
    done: Receiver<()>,
}

/// So long the window waits for ork before it goes.
const LAST: Duration = Duration::from_secs(20);

impl Outbox {
    /// `find` names the ork that gets it. The replies come out of the receiver.
    pub fn open(
        find: impl Fn() -> Result<PathBuf, Trouble> + Send + 'static,
    ) -> (Self, Receiver<Reply>) {
        let (letters, inbox) = channel::<Letter>();
        let (reply, replies) = channel();
        let (runs, done) = channel::<()>();
        thread::spawn(move || {
            let _runs = runs;
            for letter in inbox {
                if let Some(answer) = deliver(&find, &letter) {
                    reply.send(answer).ok();
                }
            }
        });
        (Self { letters, done }, replies)
    }

    /// Takes no more letters, and waits until the last one is delivered.
    pub fn close(self) {
        drop(self.letters);
        self.done.recv_timeout(LAST).ok();
    }

    /// Says at once when it cannot be sent at all.
    pub fn send(&self, order: &Order, model: &Model, can: Can) -> Result<(), Refusal> {
        let work = work_of(order);
        let calls = calls(order, model, can).map_err(|why| Refusal { work, why })?;
        let then = match order {
            Order::AskCommand(_) => Then::Waits,
            Order::WhereTo(job) => Then::Stands(job.clone()),
            Order::New(new) => Then::Began(new.id),
            _ => Then::Nothing,
        };
        let sent = self.letters.send(Letter { work, calls, then });
        sent.map_err(|_| Refusal {
            work,
            why: "It could not be sent.".into(),
        })
    }
}

fn deliver(find: &impl Fn() -> Result<PathBuf, Trouble>, letter: &Letter) -> Option<Reply> {
    let work = letter.work;
    let mut said = String::new();
    for call in &letter.calls {
        match send(find, call) {
            Ok(words) => said = words,
            // It is said again when the text itself goes out.
            Err(_) if matches!(letter.then, Then::Stands(_)) => return None,
            Err(why) => return Some(Reply::Refused(Refusal { work, why })),
        }
    }
    let refused = |why: &str| {
        Reply::Refused(Refusal {
            work,
            why: why.into(),
        })
    };
    match &letter.then {
        Then::Nothing => wire::could_not_stop(&said).map(refused),
        Then::Waits => Some(match wire::waiting(&said) {
            Some(waiting) => Reply::Waits(work?, waiting),
            None => refused("ork did not say which command runs."),
        }),
        Then::Stands(job) => {
            let (repo, public) = wire::stands(&said)?;
            Some(Reply::Stands(job.clone(), Stands { repo, public }))
        }
        Then::Began(id) => Some(Reply::Began(*id, wire::new_work(&said))),
    }
}

/// What ork said, or why it did not do it.
fn send(find: &impl Fn() -> Result<PathBuf, Trouble>, call: &Call) -> Result<String, String> {
    let end = find().and_then(|program| ork::run(&program, call, None));
    let end = end.map_err(|trouble| trouble.title().to_owned())?;
    match wire::end_of_action(end.code, &end.stderr) {
        End::Done => Ok(end.stdout),
        End::TooOld => Err("This ork cannot do that. Update ork.".into()),
        End::Refused => Err(match wire::trouble(1, &end.stderr) {
            Trouble::Said(words) if !words.is_empty() => format!("ork says no: {words}"),
            _ => "ork says no, and not why.".into(),
        }),
        End::Unsure => Err(
            "It is not certain that ork got this. Look at the work before you try again.".into(),
        ),
    }
}

fn work_of(order: &Order) -> Option<u32> {
    match order {
        Order::HoldAll(_) | Order::Repair(_) | Order::WhereTo(_) => None,
        Order::New(new) => Some(new.id),
        Order::Answer(work, _)
        | Order::Hold(work, _)
        | Order::End(work)
        | Order::Way(work, _)
        | Order::AskCommand(work)
        | Order::EndCommand(work, _) => Some(*work),
    }
}

fn calls(order: &Order, model: &Model, can: Can) -> Result<Vec<Call>, String> {
    let find = |id: u32| model.find(id).ok_or(format!("L{id} is gone."));
    Ok(match order {
        Order::Answer(id, gives) => answer(find(*id)?, gives)?,
        Order::HoldAll(None) if can.pause_all => {
            vec![wire::resume_all_call(), wire::drain_call(false)]
        }
        Order::HoldAll(None | Some(Notch::GoOn)) => vec![wire::drain_call(false)],
        Order::HoldAll(Some(Notch::NoNew)) if can.pause_all => {
            vec![wire::drain_call(true), wire::resume_all_call()]
        }
        Order::HoldAll(Some(Notch::NoNew)) => vec![wire::drain_call(true)],
        Order::HoldAll(Some(notch)) => vec![wire::pause_all_call(*notch == Notch::Now)],
        Order::Hold(id, None | Some(Notch::GoOn)) => {
            vec![wire::resume_call(*id, since(find(*id)?)?)]
        }
        Order::Hold(id, Some(Notch::Now)) => vec![wire::pause_now_call(*id)],
        Order::Hold(id, Some(_)) => vec![wire::pause_call(*id)],
        Order::End(id) => vec![wire::cancel_call(*id)],
        // These two are done in this window alone.
        Order::Way(_, Way::Branch | Way::Close) => Vec::new(),
        Order::Way(id, Way::Again) => {
            let facts = &find(*id)?.facts;
            let (Some(issue), Some(job)) = (facts.issue, &facts.job) else {
                return Err(format!(
                    "L{id} has no issue with which ork could start again."
                ));
            };
            vec![wire::issue_call(issue, job)]
        }
        Order::Way(id, Way::GoOn) => {
            return Err(format!("ork cannot go on with the branch of L{id}."));
        }
        // Any text will do to learn where one would stand.
        Order::WhereTo(job) => vec![wire::new_issue_call("Where would this stand?", job, true)],
        Order::New(new) => vec![match new.issue() {
            Some(issue) => wire::issue_call(issue, &new.job),
            None => wire::new_issue_call(&new.text, &new.job, false),
        }],
        Order::Repair(Sort::Ork) => vec![wire::setup::service_call(true)],
        Order::Repair(_) => return Err("ork has no command for this.".into()),
        Order::AskCommand(id) => vec![wire::waiting_call(*id)],
        Order::EndCommand(id, started) => vec![wire::end_command_call(*id, started)],
    })
}

fn since(work: &Work) -> Result<i64, String> {
    let since = work.facts.since;
    since.ok_or(format!("ork did not say where L{} stands.", work.id))
}

/// One call for all answers of a work, because the first one lets it go on.
fn answer(work: &Work, gives: &[(AskId, Give)]) -> Result<Vec<Call>, String> {
    let open = |id: AskId| {
        let ask = work.facts.asks.iter().find(|a| a.id == id);
        let ask = ask.filter(|a| a.until == NEVER);
        ask.ok_or(format!("L{} has gone on without this answer.", work.id))
    };
    let gives: Vec<(&Ask, &Give)> = gives
        .iter()
        .map(|(id, give)| Ok((open(*id)?, give)))
        .collect::<Result<_, String>>()?;
    let since = since(work)?;
    if gives
        .iter()
        .any(|(ask, give)| ask.told.ends && **give == Give::Ready(Ready::No))
    {
        return Ok(vec![wire::cancel_call(work.id)]);
    }
    if let [(ask, Give::Ready(ready @ (Ready::Yes | Ready::Steps(_))))] = gives[..] {
        let usd = match (ready, ask.told.money) {
            (Ready::Steps(n), Some(money)) => Some(f64::from(money.spent + n * money.step)),
            _ => None,
        };
        let call = wire::allow_call(work.id, since, &ask.told.command, usd);
        return call
            .map(|call| vec![call])
            .ok_or(format!("ork gave no command that lets L{} go on.", work.id));
    }
    let words = |(ask, give): &(&Ask, &Give)| match give {
        Give::Words(words) => words.trim().to_owned(),
        Give::Ready(Ready::Choice(place)) => ask.told.choice[*place].0.clone(),
        Give::Ready(Ready::No) => "No.".into(),
        Give::Ready(_) => "Yes.".into(),
    };
    let words: Vec<String> = gives.iter().map(words).collect();
    Ok(vec![wire::answer_call(work.id, since, words.join("\n\n"))])
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ork::tests::Fake;
    use crate::strings::model::Facts;
    use crate::strings::more::{Money, Told};
    use crate::strings::new_work::New;

    const CAN: Can = Can::all_or_nothing(true);

    fn asking(told: Vec<Told>) -> Model {
        let ask = |(number, told): (usize, Told)| Ask {
            id: AskId {
                work: 5,
                number: number as u32,
            },
            from: 1.,
            until: NEVER,
            rank: None,
            told,
        };
        let mut model = Model::default();
        model.work(5).facts = Facts {
            since: Some(77),
            asks: told.into_iter().enumerate().map(ask).collect(),
            ..Facts::default()
        };
        model
    }

    fn give(number: u32, give: Give) -> (AskId, Give) {
        (AskId { work: 5, number }, give)
    }

    fn lines(order: Order, model: &Model, can: Can) -> Vec<String> {
        let calls = calls(&order, model, can).unwrap();
        calls.iter().map(|c| c.args.join(" ")).collect()
    }

    fn told(command: &str, money: Option<Money>) -> Told {
        Told {
            command: command.split_whitespace().map(Into::into).collect(),
            money,
            ends: true,
            ..Told::default()
        }
    }

    #[test]
    fn a_yes_is_the_command_that_ork_gave() {
        let yes = |ready| Order::Answer(5, vec![give(0, Give::Ready(ready))]);
        let file = asking(vec![told("ork loop resume L5 --allow-file a.py", None)]);
        assert_eq!(
            lines(yes(Ready::Yes), &file, CAN),
            ["loop resume L5 --allow-file a.py --since 77"]
        );
        let money = Money { spent: 20, step: 4 };
        let line = "ork loop resume L5 --set budget.loop_usd=24";
        let money = asking(vec![told(line, Some(money))]);
        assert_eq!(
            lines(yes(Ready::Steps(2)), &money, CAN),
            ["loop resume L5 --set budget.loop_usd=28 --since 77"]
        );
        assert_eq!(lines(yes(Ready::No), &money, CAN), ["loop cancel L5"]);
        let other = asking(vec![told("ork loop resume L6 --allow-file a.py", None)]);
        assert!(calls(&yes(Ready::Yes), &other, CAN).is_err());
    }

    #[test]
    fn two_answers_go_out_as_one() {
        let model = asking(vec![Told::default(), Told::default()]);
        let words = |text: &str| Give::Words(text.into());
        let gives = vec![give(0, words("Take (a). ")), give(1, words("Yes, 200."))];
        let calls = calls(&Order::Answer(5, gives), &model, CAN).unwrap();
        assert_eq!(calls.len(), 1);
        assert_eq!(calls[0].args, ["loop", "answer", "L5", "--since", "77"]);
        assert_eq!(calls[0].stdin.as_deref(), Some("Take (a).\n\nYes, 200."));
    }

    #[test]
    fn an_answer_to_a_question_that_is_over_is_not_sent() {
        let mut model = asking(vec![Told::default()]);
        model.work(5).facts.asks[0].until = 9.;
        let order = Order::Answer(5, vec![give(0, Give::Words("yes".into()))]);
        assert!(calls(&order, &model, CAN).unwrap_err().contains("gone on"));
    }

    #[test]
    fn the_brake_uses_only_what_this_ork_has() {
        let model = asking(Vec::new());
        let old = Can {
            pause_all: false,
            ..CAN
        };
        let all = |notch, can| lines(Order::HoldAll(notch), &model, can);
        assert_eq!(all(Some(Notch::NoNew), old), ["loop drain"]);
        assert_eq!(all(None, old), ["loop drain --off"]);
        assert_eq!(all(None, CAN), ["loop resume --all", "loop drain --off"]);
        assert_eq!(all(Some(Notch::Now), CAN), ["loop pause --all --now"]);
        let one = |notch| lines(Order::Hold(5, notch), &model, CAN);
        assert_eq!(one(Some(Notch::AfterStep)), ["loop pause L5"]);
        assert_eq!(one(None), ["loop resume L5 --since 77"]);
        assert_eq!(
            lines(
                Order::EndCommand(5, "2026-12-26T01:02:03.450Z".into()),
                &model,
                CAN
            ),
            ["loop end-command L5 --started 2026-12-26T01:02:03.450Z --yes"]
        );
    }

    fn new(text: &str) -> Order {
        Order::New(New {
            id: 9,
            text: text.into(),
            job: "web".into(),
            at: 0.,
            sent: true,
            taken: None,
            wrong: None,
        })
    }

    #[test]
    fn a_number_and_a_sentence_become_work_in_their_own_way() {
        let mut model = asking(Vec::new());
        assert_eq!(lines(new("#738"), &model, CAN), ["issue 738 --job=web"]);
        let calls = calls(&new("Make it fast"), &model, CAN).unwrap();
        assert_eq!(calls[0].args, ["issue", "--new", "--job=web"]);
        assert_eq!(calls[0].stdin.as_deref(), Some("Make it fast"));
        let again = Order::Way(5, Way::Again);
        assert!(super::calls(&again, &model, CAN).is_err());
        let facts = &mut model.work(5).facts;
        (facts.issue, facts.job) = (Some(7), Some("web".into()));
        assert_eq!(lines(again, &model, CAN), ["issue 7 --job=web"]);
    }

    #[test]
    fn ork_says_where_it_would_stand_and_what_it_made() {
        let script = r#"case "$*" in
            *--dry-run) cat > /dev/null; echo '{"repo":"ada/web","public":true,"title":"x","body":"x"}';;
            *) cat > /dev/null; echo '#738 https://git.example/738'; echo 'L423 starts';;
            esac"#;
        let fake = Fake::new("outbox-new", script);
        let program = fake.program();
        let (outbox, replies) = Outbox::open(move || Ok(program.clone()));
        let model = asking(Vec::new());
        let reply = |order: Order| {
            outbox.send(&order, &model, CAN).unwrap();
            replies.recv_timeout(Duration::from_secs(10)).unwrap()
        };
        let stands = Stands {
            repo: "ada/web".into(),
            public: Some(true),
        };
        assert_eq!(
            reply(Order::WhereTo("web".into())),
            Reply::Stands("web".into(), stands)
        );
        assert_eq!(reply(new("Make it fast")), Reply::Began(9, Some(423)));
    }

    #[test]
    fn a_no_of_ork_comes_back_with_its_words() {
        let script = "echo 'ork: L5 has moved since 77' >&2; exit 3";
        let fake = Fake::new("outbox-no", script);
        let program = fake.program();
        let (outbox, replies) = Outbox::open(move || Ok(program.clone()));
        let model = asking(Vec::new());
        outbox.send(&Order::End(5), &model, CAN).unwrap();
        let reply = replies.recv_timeout(Duration::from_secs(10)).unwrap();
        let why = "ork says no: L5 has moved since 77".into();
        assert_eq!(reply, Reply::Refused(Refusal { work: Some(5), why }));
    }

    #[test]
    fn the_words_go_through_stdin() {
        let script = r#"cat > "$(dirname "$0")/got"; echo "$@" > "$(dirname "$0")/args""#;
        let fake = Fake::new("outbox-words", script);
        let program = fake.program();
        let (outbox, replies) = Outbox::open(move || Ok(program.clone()));
        let model = asking(vec![Told::default()]);
        let order = Order::Answer(5, vec![give(0, Give::Words("Take (b).".into()))]);
        outbox.send(&order, &model, CAN).unwrap();
        outbox.close();
        assert!(replies.try_recv().is_err());
        let read = |name| std::fs::read_to_string(fake.0.join(name)).unwrap();
        assert_eq!(read("got"), "Take (b).");
        assert_eq!(read("args"), "loop answer L5 --since 77\n");
    }

    #[test]
    fn ork_says_which_command_it_would_end_and_ends_only_that_one() {
        let script = r#"case "$*" in
            "loop end-command L5")
                echo 'L5: the agent of u3 waits for this command, started 2026-12-26T01:02:03.450Z'
                printf '%s\n' 'sleep 900 &&' '  make' 'Nothing is changed. To end it: ork loop end-command L5';;
            *) printf 'ork: L5: the command that runs now did not start at the given time; nothing is ended.\nstarted later\nmake all\n' >&2
                exit 3;;
            esac"#;
        let fake = Fake::new("outbox-command", script);
        let program = fake.program();
        let (outbox, replies) = Outbox::open(move || Ok(program.clone()));
        let model = asking(Vec::new());
        let reply = |order: Order| {
            outbox.send(&order, &model, CAN).unwrap();
            replies.recv_timeout(Duration::from_secs(10)).unwrap()
        };
        let Reply::Waits(5, waiting) = reply(Order::AskCommand(5)) else {
            panic!("no command");
        };
        assert_eq!(waiting.started, "2026-12-26T01:02:03.450Z");
        assert_eq!(waiting.line, "sleep 900 &&\n  make");
        let Reply::Refused(refusal) = reply(Order::EndCommand(5, waiting.started)) else {
            panic!("it is another one");
        };
        assert!(
            refusal.why.ends_with("nothing is ended."),
            "{}",
            refusal.why
        );
    }
}
