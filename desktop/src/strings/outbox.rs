//! What the user has decided, as commands of ork. They go out on three ways beside each other, so that a
//! slow one holds up only what has to come after it.
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread;
use std::time::Duration;

use super::ask::{Ask, AskId};
use super::brake::Notch;
use super::hand::{Can, Give, Order, Ready, Way};
use super::model::{Model, Work};
use super::new_work::Stands;
use super::source::NEVER;
use crate::model::State;
use crate::ork::{self, Call, READ_LIMIT, Trouble};
use crate::wire::{self, End, Waiting};

/// What came of an order.
#[derive(Clone, PartialEq, Debug)]
pub enum Reply {
    /// ork has said yes.
    Taken(Order),
    /// ork did not do it, and says why. `reached` is whether it ever got it.
    Refused {
        order: Order,
        why: String,
        reached: bool,
    },
    /// ork has it for long already and says nothing.
    Slow(Order),
    /// All is held back, but a step of a work goes on.
    StillRuns(String),
    /// The agent of this work waits for this command.
    Waits(u32, Waiting),
    /// An issue of this job would stand here.
    Stands(String, Stands),
    /// ork has made a work of what was new here.
    Began(u32, Option<u32>),
}

struct Letter {
    order: Order,
    parts: Vec<Part>,
}

#[derive(Clone, PartialEq, Debug)]
enum Part {
    Call(Call),
    /// Lets a paused work go on. A pause moves the work, so where it stands is read just before.
    Resume(u32),
}

/// Each keeps its order, and none waits for another.
struct Ways {
    /// Stops and answers: they change only the state of ork.
    acts: Sender<Letter>,
    /// They ask GitHub, which can take long.
    works: Sender<Letter>,
    /// They change nothing.
    questions: Sender<Letter>,
}

pub struct Outbox {
    ways: Option<Ways>,
    /// Says nothing, and is gone when all acts are delivered.
    done: Receiver<()>,
    replies: Replies,
}

/// What ork has answered. The feed reads it, and at the end the window itself.
#[derive(Clone)]
pub struct Replies(Arc<Mutex<Receiver<Reply>>>);

impl Replies {
    pub fn all(&self) -> Vec<Reply> {
        let replies = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        replies.try_iter().collect()
    }
}

/// So long the window waits for ork before it goes.
const LAST: Duration = Duration::from_secs(20);
/// After this time he hears that ork has not answered.
const SLOW: Duration = Duration::from_millis(if cfg!(test) { 300 } else { 15_000 });

impl Outbox {
    /// `find` names the ork that gets it.
    pub fn open(
        find: impl Fn() -> Result<PathBuf, Trouble> + Send + Sync + 'static,
    ) -> (Self, Replies) {
        let find: Arc<Find> = Arc::new(find);
        let (reply, replies) = channel();
        let (runs, done) = channel::<()>();
        let way = |runs: Option<Sender<()>>| {
            let (letters, inbox) = channel::<Letter>();
            let (find, reply) = (find.clone(), reply.clone());
            thread::spawn(move || {
                let runs = runs;
                for letter in inbox {
                    let answers = match runs {
                        Some(_) => in_time(&reply, &letter.order, || deliver(&*find, &letter)),
                        None => ask(&*find, &letter).into_iter().collect(),
                    };
                    for answer in answers {
                        reply.send(answer).ok();
                    }
                }
            });
            letters
        };
        let ways = Ways {
            acts: way(Some(runs.clone())),
            works: way(Some(runs)),
            questions: way(None),
        };
        let replies = Replies(Arc::new(Mutex::new(replies)));
        let outbox = Self {
            ways: Some(ways),
            done,
            replies: replies.clone(),
        };
        (outbox, replies)
    }

    /// Takes no more letters, waits until the last act is delivered and says what came of them.
    pub fn close(&mut self) -> Vec<Reply> {
        self.ways = None;
        self.done.recv_timeout(LAST).ok();
        self.replies.all()
    }

    /// Says at once when it cannot be sent at all.
    pub fn send(&self, order: &Order, model: &Model, can: Can) -> Result<(), String> {
        let parts = parts(order, model, can)?;
        let closed = || "The window closes.".to_owned();
        let ways = self.ways.as_ref().ok_or_else(closed)?;
        let way = match order {
            Order::WhereTo(_) | Order::AskCommand(_) => &ways.questions,
            Order::New(_) | Order::Way(..) => &ways.works,
            Order::Answer(..)
            | Order::HoldAll(_)
            | Order::Hold(..)
            | Order::End(_)
            | Order::OutOfQueue(_)
            | Order::EndCommand(..) => &ways.acts,
        };
        let order = order.clone();
        way.send(Letter { order, parts }).map_err(|_| closed())
    }
}

type Find = dyn Fn() -> Result<PathBuf, Trouble> + Send + Sync;

/// Says so when it takes long.
fn in_time<T>(reply: &Sender<Reply>, order: &Order, work: impl FnOnce() -> T) -> T {
    let (over, waits) = channel::<()>();
    thread::scope(|scope| {
        scope.spawn(move || {
            if waits.recv_timeout(SLOW) == Err(RecvTimeoutError::Timeout) {
                reply.send(Reply::Slow(order.clone())).ok();
            }
        });
        let result = work();
        drop(over);
        result
    })
}

fn deliver(find: &Find, letter: &Letter) -> Vec<Reply> {
    let order = || letter.order.clone();
    let mut said = String::new();
    for part in &letter.parts {
        let sent = match part {
            Part::Call(call) => send(find, call, None),
            Part::Resume(id) => resume(find, *id).and_then(|call| send(find, &call, None)),
        };
        match sent {
            Ok(words) => said = words,
            Err(No { why, reached }) => {
                let order = order();
                return vec![Reply::Refused {
                    order,
                    why,
                    reached,
                }];
            }
        }
    }
    let runs_on = wire::could_not_stop(&said).map(|words| Reply::StillRuns(words.into()));
    let yes = match &letter.order {
        Order::New(new) => Reply::Began(new.id, wire::new_work(&said)),
        _ => Reply::Taken(order()),
    };
    [yes].into_iter().chain(runs_on).collect()
}

/// A question that ork does not answer is no harm: where new work stands is said again when it goes out.
fn ask(find: &Find, letter: &Letter) -> Option<Reply> {
    let [Part::Call(call)] = &letter.parts[..] else {
        return None;
    };
    let said = send(find, call, Some(READ_LIMIT));
    match &letter.order {
        Order::WhereTo(job) => {
            let (repo, public) = wire::stands(&said.ok()?)?;
            Some(Reply::Stands(job.clone(), Stands { repo, public }))
        }
        Order::AskCommand(work) => {
            let refused = |no: No| Reply::Refused {
                order: letter.order.clone(),
                why: no.why,
                reached: true,
            };
            let silent = || No::of("ork did not say which command runs.");
            let waiting = said.and_then(|said| wire::waiting(&said).ok_or_else(silent));
            Some(waiting.map_or_else(refused, |waiting| Reply::Waits(*work, waiting)))
        }
        _ => None,
    }
}

/// Why ork did not do it, and whether it ever got the command.
struct No {
    why: String,
    reached: bool,
}

impl No {
    fn of(why: impl Into<String>) -> Self {
        Self {
            why: why.into(),
            reached: true,
        }
    }
}

/// What ork said, or why it did not do it.
fn send(find: &Find, call: &Call, limit: Option<Duration>) -> Result<String, No> {
    let end = find().and_then(|program| ork::run(&program, call, limit));
    let end = end.map_err(|trouble| No {
        why: format!("{}.", trouble.title()),
        reached: matches!(trouble, Trouble::Ended | Trouble::Slow(_)),
    })?;
    let said = |words: &str| match wire::trouble(1, words) {
        Trouble::Said(words) if !words.is_empty() => Some(words),
        _ => None,
    };
    match wire::end_of_action(end.code, &end.stderr) {
        End::Done => Ok(end.stdout),
        End::TooOld => Err(No::of("This ork cannot do that. Update ork.")),
        End::Refused => Err(No::of(match said(&end.stderr) {
            Some(words) => format!("ork says no: {words}"),
            None => "ork says no, and not why.".into(),
        })),
        End::Unsure => {
            let why = "It is not certain that ork did this. Look at the work before you try again.";
            let words = said(&end.stderr).map(|words| format!(" ork says: {words}"));
            Err(No::of(format!("{why}{}", words.unwrap_or_default())))
        }
    }
}

/// Only a work that is still paused goes on: one that asks something by now would take it for a yes.
fn resume(find: &Find, id: u32) -> Result<Call, No> {
    let day = send(find, &wire::day_call(1), Some(READ_LIMIT))?;
    let day = wire::day(&day).map_err(|trouble| No::of(format!("{}.", trouble.title())))?;
    let work = day.works.into_iter().find(|w| w.id == id);
    let work = work.filter(|w| w.state == State::Paused);
    let since = work.and_then(|w| w.since);
    let since = since.ok_or_else(|| No::of(format!("L{id} is not paused any more.")))?;
    Ok(wire::resume_call(id, since))
}

fn parts(order: &Order, model: &Model, can: Can) -> Result<Vec<Part>, String> {
    let find = |id: u32| model.find(id).ok_or(format!("L{id} is gone."));
    let calls = match order {
        Order::Answer(id, give) => vec![answer(find(id.work)?, *id, give)?],
        Order::HoldAll(None) if can.pause_all => {
            vec![wire::resume_all_call(), wire::drain_call(false)]
        }
        Order::HoldAll(None | Some(Notch::GoOn)) => vec![wire::drain_call(false)],
        Order::HoldAll(Some(Notch::NoNew)) if can.pause_all => {
            vec![wire::drain_call(true), wire::resume_all_call()]
        }
        Order::HoldAll(Some(Notch::NoNew)) => vec![wire::drain_call(true)],
        Order::HoldAll(Some(notch)) => vec![wire::pause_all_call(*notch == Notch::Now)],
        Order::Hold(id, None | Some(Notch::GoOn)) => return Ok(vec![Part::Resume(*id)]),
        Order::Hold(id, Some(Notch::Now)) => vec![wire::pause_now_call(*id)],
        Order::Hold(id, Some(_)) => vec![wire::pause_call(*id)],
        Order::OutOfQueue(id) if can.only_queued => {
            vec![wire::cancel_queued_call(*id, find(*id)?.facts.since)]
        }
        Order::End(id) | Order::OutOfQueue(id) => vec![wire::cancel_call(*id)],
        // This is done in this window alone.
        Order::Way(_, Way::Close) => Vec::new(),
        Order::Way(id, Way::Again) => {
            let facts = &find(*id)?.facts;
            let (Some(issue), Some(job)) = (facts.issue, &facts.job) else {
                return Err(format!(
                    "L{id} has no issue with which ork could start again."
                ));
            };
            vec![wire::issue_call(issue, job)]
        }
        // Any text will do to learn where one would stand.
        Order::WhereTo(job) => vec![wire::new_issue_call("Where would this stand?", job, true)],
        Order::New(new) => vec![match new.issue() {
            Some(issue) => wire::issue_call(issue, &new.job),
            None => wire::new_issue_call(&new.text, &new.job, false),
        }],
        Order::AskCommand(id) => vec![wire::waiting_call(*id)],
        Order::EndCommand(id, started) => vec![wire::end_command_call(*id, started)],
    };
    Ok(calls.into_iter().map(Part::Call).collect())
}

fn since(work: &Work) -> Result<i64, String> {
    let since = work.facts.since;
    since.ok_or(format!("ork did not say where L{} stands.", work.id))
}

fn answer(work: &Work, id: AskId, give: &Give) -> Result<Call, String> {
    let ask = work.facts.asks.iter().find(|a| a.id == id);
    let ask: &Ask = ask
        .filter(|a| a.until == NEVER)
        .ok_or(format!("L{} has gone on without this answer.", work.id))?;
    let since = since(work)?;
    if let Some(words) = give.words() {
        return Ok(wire::answer_call(work.id, since, words.trim().into()));
    }
    let usd = match (give, ask.told.money) {
        (Give::Ready(Ready::No), _) => return Ok(wire::cancel_call(work.id)),
        (Give::Ready(Ready::Steps(n)), Some(money)) => {
            Some(f64::from(money.spent + n * money.step))
        }
        _ => None,
    };
    let call = wire::allow_call(work.id, since, &ask.told.command, usd);
    call.ok_or(format!("ork gave no command that lets L{} go on.", work.id))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ork::tests::Fake;
    use crate::strings::ask::{Money, Told};
    use crate::strings::model::Facts;
    use crate::strings::new_work::New;

    const CAN: Can = Can::all_or_nothing(true);

    const ID: AskId = AskId { work: 5, number: 0 };

    fn asking(told: Option<Told>) -> Model {
        let ask = |told| Ask {
            id: ID,
            from: 1.,
            until: NEVER,
            told,
        };
        let mut model = Model::default();
        model.work(5).facts = Facts {
            since: Some(77),
            asks: told.into_iter().map(ask).collect(),
            ..Facts::default()
        };
        model
    }

    fn lines(order: Order, model: &Model, can: Can) -> Vec<String> {
        let words = |part: Part| match part {
            Part::Call(call) => call.args.join(" "),
            Part::Resume(id) => format!("resume L{id}"),
        };
        let parts = parts(&order, model, can).unwrap();
        parts.into_iter().map(words).collect()
    }

    fn told(command: &str, money: Option<Money>) -> Told {
        Told {
            command: command.split_whitespace().map(Into::into).collect(),
            money,
            ..Told::default()
        }
    }

    #[test]
    fn a_yes_is_the_command_that_ork_gave() {
        let yes = |ready| Order::Answer(ID, Give::Ready(ready));
        let file = asking(Some(told("ork loop resume L5 --allow-file a.py", None)));
        assert_eq!(
            lines(yes(Ready::Yes), &file, CAN),
            ["loop resume L5 --allow-file a.py --since 77"]
        );
        let money = Money { spent: 20, step: 4 };
        let line = "ork loop resume L5 --set budget.loop_usd=24";
        let money = asking(Some(told(line, Some(money))));
        assert_eq!(
            lines(yes(Ready::Steps(2)), &money, CAN),
            ["loop resume L5 --set budget.loop_usd=28 --since 77"]
        );
        assert_eq!(lines(yes(Ready::No), &money, CAN), ["loop cancel L5"]);
        let other = asking(Some(told("ork loop resume L6 --allow-file a.py", None)));
        assert!(parts(&yes(Ready::Yes), &other, CAN).is_err());
    }

    #[test]
    fn a_work_leaves_the_queue_only_while_it_waits_if_ork_can_tell() {
        let model = asking(None);
        let out = |only_queued| {
            let can = Can { only_queued, ..CAN };
            lines(Order::OutOfQueue(5), &model, can)
        };
        assert_eq!(out(true), ["loop cancel L5 --queued --since 77"]);
        assert_eq!(out(false), ["loop cancel L5"]);
    }

    #[test]
    fn an_answer_to_a_question_that_is_over_is_not_sent() {
        let mut model = asking(Some(Told::default()));
        model.work(5).facts.asks[0].until = 9.;
        let order = Order::Answer(ID, Give::Words("yes".into()));
        assert!(parts(&order, &model, CAN).unwrap_err().contains("gone on"));
    }

    #[test]
    fn the_brake_uses_only_what_this_ork_has() {
        let model = asking(None);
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
        assert_eq!(one(None), ["resume L5"]);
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
            made: None,
            wrong: None,
        })
    }

    #[test]
    fn a_number_and_a_sentence_become_work_in_their_own_way() {
        let mut model = asking(None);
        assert_eq!(lines(new("#738"), &model, CAN), ["issue 738 --job=web"]);
        let parts = parts(&new("Make it fast"), &model, CAN).unwrap();
        let [Part::Call(call)] = &parts[..] else {
            panic!("{parts:?}");
        };
        assert_eq!(call.args, ["issue", "--new", "--job=web"]);
        assert_eq!(call.stdin.as_deref(), Some("Make it fast"));
        let again = Order::Way(5, Way::Again);
        assert!(super::parts(&again, &model, CAN).is_err());
        let facts = &mut model.work(5).facts;
        (facts.issue, facts.job) = (Some(7), Some("web".into()));
        assert_eq!(lines(again, &model, CAN), ["issue 7 --job=web"]);
    }

    fn post(name: &str, script: &str) -> (Fake, Outbox) {
        let fake = Fake::new(name, script);
        let program = fake.program();
        let (outbox, _) = Outbox::open(move || Ok(program.clone()));
        (fake, outbox)
    }

    fn next(outbox: &Outbox) -> Reply {
        let replies = outbox.replies.0.lock().unwrap();
        replies.recv_timeout(Duration::from_secs(10)).unwrap()
    }

    #[test]
    fn ork_says_where_it_would_stand_and_what_it_made() {
        let script = r#"case "$*" in
            *--dry-run) cat > /dev/null; echo '{"repo":"ada/web","public":true,"title":"x","body":"x"}';;
            *) cat > /dev/null; echo '#738 https://git.example/738'; echo 'L423 starts';;
            esac"#;
        let (_fake, outbox) = post("outbox-new", script);
        let model = asking(None);
        let reply = |order: Order| {
            outbox.send(&order, &model, CAN).unwrap();
            next(&outbox)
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
        let (_fake, outbox) = post("outbox-no", script);
        let model = asking(None);
        outbox.send(&Order::End(5), &model, CAN).unwrap();
        let no = Reply::Refused {
            order: Order::End(5),
            why: "ork says no: L5 has moved since 77".into(),
            reached: true,
        };
        assert_eq!(next(&outbox), no);
    }

    #[test]
    fn the_words_go_through_stdin() {
        let script = r#"cat > "$(dirname "$0")/got"; echo "$@" > "$(dirname "$0")/args""#;
        let (fake, mut outbox) = post("outbox-words", script);
        let model = asking(Some(Told::default()));
        let order = Order::Answer(ID, Give::Words("Take (b). ".into()));
        outbox.send(&order, &model, CAN).unwrap();
        assert_eq!(outbox.close(), [Reply::Taken(order)]);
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
        let (_fake, outbox) = post("outbox-command", script);
        let model = asking(None);
        let reply = |order: Order| {
            outbox.send(&order, &model, CAN).unwrap();
            next(&outbox)
        };
        let Reply::Waits(5, waiting) = reply(Order::AskCommand(5)) else {
            panic!("no command");
        };
        assert_eq!(waiting.started, "2026-12-26T01:02:03.450Z");
        assert_eq!(waiting.line, "sleep 900 &&\n  make");
        let Reply::Refused { why, .. } = reply(Order::EndCommand(5, waiting.started)) else {
            panic!("it is another one");
        };
        assert!(why.ends_with("nothing is ended."), "{why}");
    }
    /// GitHub does not answer the question where new work would stand, and ork not the work itself.
    const HANGS: &str = r#"d="$(dirname "$0")"
        case "$*" in issue*) cat > /dev/null; exec sleep 12;; esac
        echo "$*" >> "$d/did""#;

    #[test]
    fn a_stop_waits_for_no_other_command() {
        let (fake, outbox) = post("outbox-hangs", HANGS);
        let model = Model::default();
        let stop = Order::HoldAll(Some(Notch::Now));
        for order in [
            Order::WhereTo("web".into()),
            new("Make it fast"),
            stop.clone(),
        ] {
            outbox.send(&order, &model, CAN).unwrap();
        }
        assert_eq!(next(&outbox), Reply::Taken(stop));
        assert!(fake.0.join("did").exists());
        let slow = next(&outbox);
        assert!(
            matches!(slow, Reply::Slow(Order::New(_))),
            "he hears that it takes long: {slow:?}"
        );
    }

    #[test]
    fn closing_waits_for_acts_and_not_for_questions() {
        let (fake, mut outbox) = post("outbox-closes", HANGS);
        let (model, stop) = (Model::default(), Order::HoldAll(Some(Notch::Now)));
        for order in [Order::WhereTo("web".into()), stop.clone()] {
            outbox.send(&order, &model, CAN).unwrap();
        }
        let begin = std::time::Instant::now();
        assert_eq!(outbox.close(), [Reply::Taken(stop)]);
        assert!(begin.elapsed() < Duration::from_secs(8));
        assert!(fake.0.join("did").exists());
    }

    fn why_of(name: &str, script: &str) -> (String, bool) {
        let (_fake, outbox) = post(name, script);
        outbox.send(&Order::End(5), &asking(None), CAN).unwrap();
        match next(&outbox) {
            Reply::Refused { why, reached, .. } => (why, reached),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn a_failure_is_told_in_the_words_of_ork() {
        let script = "echo 'ork: a process still runs after the signals' >&2; exit 1";
        let (why, reached) = why_of("outbox-one", script);
        assert!(why.contains("not certain") && why.contains("still runs"));
        assert!(reached);
    }

    #[test]
    fn what_never_got_to_ork_is_known_as_that() {
        let (outbox, _) = Outbox::open(|| Err(Trouble::Missing));
        let order = Order::End(5);
        outbox.send(&order, &asking(None), CAN).unwrap();
        let why = "ork was not found.".into();
        let reached = false;
        let no = Reply::Refused {
            order,
            why,
            reached,
        };
        assert_eq!(next(&outbox), no);
    }

    #[test]
    fn a_step_that_runs_on_does_not_make_the_stop_untrue() {
        let script = "echo 'L2 paused; u3 (green) could not be stopped and still runs'";
        let (_fake, outbox) = post("outbox-on", script);
        let stop = Order::HoldAll(Some(Notch::Now));
        outbox.send(&stop, &Model::default(), CAN).unwrap();
        assert_eq!(next(&outbox), Reply::Taken(stop));
        assert!(matches!(next(&outbox), Reply::StillRuns(_)));
    }

    #[test]
    fn a_paused_work_goes_on_from_where_the_pause_has_left_it() {
        let script = r#"d="$(dirname "$0")"
            case "$1" in
            snapshot) cat "$d/day";;
            *) echo "$*" >> "$d/did";;
            esac"#;
        let (fake, outbox) = post("outbox-resume", script);
        let day = |state: &str| {
            let mut day: serde_json::Value = serde_json::from_str(wire::tests::DAY).unwrap();
            let work = &mut day["loops"][0];
            (work["id"], work["state"], work["since"]) = (5.into(), state.into(), 99.into());
            std::fs::write(fake.0.join("day"), day.to_string()).unwrap();
        };
        let resume = Order::Hold(5, None);
        day("paused");
        outbox.send(&resume, &asking(None), CAN).unwrap();
        assert_eq!(next(&outbox), Reply::Taken(resume.clone()));
        let did = std::fs::read_to_string(fake.0.join("did")).unwrap();
        assert_eq!(did, "loop resume L5 --since 99\n");
        day("parked");
        outbox.send(&resume, &asking(None), CAN).unwrap();
        let no = next(&outbox);
        assert!(matches!(no, Reply::Refused { .. }), "it asks now: {no:?}");
    }
}
