use std::path::Path;
use std::sync::LazyLock;

use super::super::feed::{Feed, Folder};
use super::super::model::Facts;
use super::*;
use crate::wire::Waiting;

/// A work that waits for its start.
const QUEUED: u32 = 6;

static MODEL: LazyLock<Model> = LazyLock::new(model);

fn model() -> Model {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/strings");
    let mut model = Model::default();
    Folder::new(&path).news().tell(&mut model);
    model.work(QUEUED).tell(Facts {
        title: "Order the books by their back".into(),
        queued: Some(0),
        ..Facts::default()
    });
    model
}

static PROJECTS: LazyLock<Vec<Project>> = LazyLock::new(|| {
    let project = |job: &str| Project {
        job: job.into(),
        name: job.into(),
        stands: None,
    };
    ["library", "web"].map(project).into()
});

const CAN: Can = Can::all_or_nothing(true);
const DECISION: AskId = AskId { work: 3, number: 0 };
const FILE: AskId = AskId { work: 3, number: 1 };

fn world(clock: f64) -> World<'static> {
    World {
        model: &MODEL,
        // The last thing that anyone did was to begin a command, five minutes ago.
        end: MODEL.span().unwrap().1 + 300.,
        clock,
        rows: &[2, 5, QUEUED, 4],
        projects: &PROJECTS,
        page: 8,
        can: CAN,
    }
}

fn hand() -> Hand {
    Hand {
        at: world(0.).end,
        ..Hand::default()
    }
}

fn press(hand: &mut Hand, clock: f64, keys: &[Key]) -> Vec<Effect> {
    let world = world(clock);
    hand.settle(&world);
    let effects = keys.iter().flat_map(|key| {
        let effects = hand.press(*key, &world);
        hand.settle(&world);
        effects
    });
    effects.collect()
}

fn write(hand: &mut Hand, words: &str) {
    hand.write(words, &world(0.));
}

fn trouble(sort: Sort) -> Option<Trouble> {
    let (from, why) = (world(0.).end, "Why.".into());
    Some(Trouble { sort, from, why })
}

/// What ork says about the command that work 5 waits for.
fn waiting() -> Waiting {
    Waiting {
        started: "then".into(),
        line: "make all\nmake clean".into(),
    }
}

/// The window in a state, in the middle of its lists, with something that can be taken back.
fn in_mode(mode: Mode) -> Hand {
    let mut hand = hand();
    let brake = [Key::Down, Key::Down, Key::ShiftP, Key::Enter];
    press(&mut hand, -5., &brake);
    let page = |hand: &mut Hand, id| {
        hand.view = View::All;
        hand.open(id);
    };
    match mode {
        Mode::Rows => {}
        Mode::Silent => {
            hand.take(Pick::Work(5));
        }
        Mode::SilentReady => {
            hand.take(Pick::Work(5));
            press(&mut hand, 0., &[Key::Right]);
            hand.waits(5, waiting());
        }
        Mode::Question => {
            press(&mut hand, 0., &[Key::Up]);
        }
        Mode::QuestionReady => {
            press(&mut hand, 0., &[Key::Up, Key::Right]);
        }
        Mode::SilentPage => page(&mut hand, 5),
        Mode::SilentPageReady => {
            page(&mut hand, 5);
            press(&mut hand, 0., &[Key::Right]);
            hand.waits(5, waiting());
        }
        Mode::QuestionPage => page(&mut hand, 3),
        Mode::QuestionPageReady => {
            page(&mut hand, 3);
            press(&mut hand, 0., &[Key::X]);
        }
        Mode::Work => page(&mut hand, 2),
        Mode::Ended => page(&mut hand, 4),
        Mode::EndedReady => {
            page(&mut hand, 4);
            press(&mut hand, 0., &[Key::Digit(2)]);
        }
        Mode::Merged => page(&mut hand, 1),
        Mode::PieceOut => {
            page(&mut hand, 1);
            press(&mut hand, 0., &[Key::X]);
        }
        Mode::Change => {
            page(&mut hand, 5);
            press(&mut hand, 0., &[Key::Enter, Key::Down]);
        }
        Mode::ChangeStill => {
            page(&mut hand, 1);
            press(&mut hand, 0., &[Key::Enter, Key::Down]);
        }
        Mode::Day => {
            press(&mut hand, 0., &[Key::D, Key::Down]);
        }
        Mode::Weeks => {
            press(&mut hand, 0., &[Key::D, Key::D]);
        }
        Mode::Past => {
            press(&mut hand, 0., &[Key::PageUp, Key::PageUp]);
        }
        Mode::PastPage => {
            page(&mut hand, 2);
            press(&mut hand, 0., &[Key::PageUp, Key::PageUp]);
        }
        Mode::Brake => {
            press(&mut hand, 0., &[Key::P, Key::Left]);
        }
        Mode::TypesFind => {
            press(&mut hand, 0., &[Key::F]);
            write(&mut hand, "shelf");
            press(&mut hand, 0., &[Key::Down]);
        }
        Mode::TypesTime => {
            press(&mut hand, 0., &[Key::T, Key::Up]);
        }
        Mode::TypesWords => {
            press(&mut hand, 0., &[Key::Up, Key::W]);
            write(&mut hand, "Yes, but only");
        }
        Mode::Sheet => {
            press(&mut hand, 0., &[Key::Help]);
        }
        Mode::Trouble => {
            hand.chosen = None;
            hand.trouble = trouble(Sort::Login);
        }
        Mode::TroubleGuarded => {
            hand.chosen = None;
            hand.trouble = trouble(Sort::Disk);
        }
        Mode::TroubleReady => {
            hand.chosen = None;
            hand.trouble = trouble(Sort::Disk);
            press(&mut hand, 0., &[Key::Right]);
        }
        Mode::TroubleChosen => {
            hand.trouble = trouble(Sort::Disk);
            hand.take(Pick::Work(5));
        }
        // A question comes before a trouble that lets them work, so all have to be answered.
        Mode::TroubleBeside => {
            hand.chosen = None;
            hand.trouble = trouble(Sort::Net);
            press(&mut hand, -4., &[Key::X, Key::Enter]);
            press(&mut hand, -3., &[Key::X, Key::Enter]);
        }
        Mode::Queued => hand.take(Pick::Work(QUEUED)),
        Mode::QueuedReady => {
            hand.take(Pick::Work(QUEUED));
            press(&mut hand, 0., &[Key::X]);
        }
        Mode::TypesNew => {
            press(&mut hand, 0., &[Key::N]);
            write(&mut hand, "Print the shelves too");
        }
        Mode::TypesLine => {
            hand.view = View::Page;
            hand.field = Some(Field::Line(Line::Folder));
        }
        Mode::First | Mode::FirstRuns | Mode::FirstReady | Mode::Itself => {
            hand.view = View::Page;
            hand.page = match mode {
                Mode::First => Page::First,
                Mode::FirstRuns => Page::Runs,
                Mode::FirstReady => Page::Ready,
                _ => Page::Opened,
            };
        }
        Mode::ComingBack => {
            hand.view = View::Day;
            let (begin, left) = (0., world(0.).end - 7000.);
            hand.film = Some(Film { begin, left });
        }
    }
    assert_eq!(hand.mode(&world(0.)), mode);
    hand.settle(&world(0.));
    hand
}

#[test]
fn every_key_does_in_every_state_what_the_table_says() {
    for mode in Mode::ALL {
        for key in Key::ALL {
            let before = in_mode(mode);
            let mut after = before.clone();
            let effects = after.press(key, &world(1.));
            let same = after == before && effects.is_empty();
            match does(mode, key) {
                Do::Nothing(why) => {
                    assert!(
                        !why.is_empty(),
                        "{mode:?} {key:?} does nothing without a reason"
                    );
                    assert!(same, "{mode:?} {key:?} says that it does nothing");
                }
                // The letters of the two text fields go to the field itself.
                Do::Letter if mode != Mode::TypesTime => assert!(same, "{mode:?} {key:?}"),
                _ => assert!(!same, "{mode:?} {key:?} does nothing and does not say so"),
            }
        }
    }
}

#[test]
fn escape_never_changes_what_the_agents_do() {
    for mode in Mode::ALL {
        let mut hand = in_mode(mode);
        let holds = hand.holds.clone();
        assert!(holds.of(Some(2)).is_some());
        for clock in 1..9 {
            let effects = hand.press(Key::Escape, &world(f64::from(clock) / 10.));
            let of_the_window = |e: &Effect| *e == Effect::Part(Do::PartOut);
            assert!(effects.iter().all(of_the_window), "{mode:?}");
        }
        assert_eq!(hand.holds, holds, "{mode:?}");
        let last = match mode {
            Mode::Trouble => Mode::Trouble,
            Mode::TroubleGuarded | Mode::TroubleReady | Mode::TroubleChosen => Mode::TroubleGuarded,
            Mode::TypesLine => Mode::First,
            Mode::TroubleBeside
            | Mode::First
            | Mode::FirstRuns
            | Mode::FirstReady
            | Mode::Itself => mode,
            _ => Mode::Question,
        };
        assert_eq!(hand.mode(&world(1.)), last, "{mode:?}");
    }
}

#[test]
fn an_answer_goes_out_after_its_time_and_can_be_taken_back_before() {
    let mut hand = hand();
    press(&mut hand, 0., &[Key::Right, Key::Right]);
    assert_eq!(hand.ready(DECISION), Some(Ready::Choice(1)));
    press(&mut hand, 0., &[Key::Enter]);
    assert_eq!(hand.asked(&world(0.)).unwrap().id, FILE);
    assert!(hand.waits_for_this(FILE));
    assert_eq!(
        hand.due(&world(9.)),
        [],
        "the work still asks something else"
    );
    press(&mut hand, 9., &[Key::Right, Key::Enter]);
    assert_eq!(hand.due(&world(16.)), []);
    let answer = Order::Answer(
        3,
        vec![
            (DECISION, Give::Ready(Ready::Choice(1))),
            (FILE, Give::Ready(Ready::Yes)),
        ],
    );
    assert_eq!(hand.due(&world(17.)), [answer]);
    assert_eq!(hand.due(&world(30.)), [], "only once");
}

#[test]
fn enter_pressed_twice_by_accident_goes_nowhere() {
    let mut hand = hand();
    press(&mut hand, 5., &[Key::Digit(1), Key::Enter]);
    press(&mut hand, 5.3, &[Key::Enter]);
    assert_eq!(hand.view, View::All);
    press(&mut hand, 5.7, &[Key::Enter]);
    assert_eq!(hand.view, View::All, "the next question has just come");
    press(&mut hand, 5.9, &[Key::Enter]);
    assert_eq!(hand.view, View::One(3));
}

#[test]
fn a_question_to_which_he_went_himself_is_read() {
    let mut hand = in_mode(Mode::Rows);
    press(&mut hand, 5., &[Key::Up]);
    assert_eq!(hand.mode(&world(5.)), Mode::Question);
    press(&mut hand, 5.1, &[Key::Enter]);
    assert_eq!(hand.view, View::One(3));
}

#[test]
fn a_command_that_ends_by_itself_is_not_ended_any_more() {
    let mut hand = in_mode(Mode::SilentReady);
    let mut model = model();
    let work = model.work(5);
    work.acts.iter_mut().for_each(|act| act.end = hand.at);
    let world = World {
        model: &model,
        ..world(1.)
    };
    hand.settle(&world);
    assert_eq!(hand.said(1.), Some("The command has ended by itself."));
}

#[test]
fn an_ended_work_waits_until_its_user_has_chosen() {
    let mut hand = in_mode(Mode::EndedReady);
    let waits = |hand: &Hand| {
        hand.undecided(&MODEL)
            .iter()
            .map(|w| w.id)
            .collect::<Vec<_>>()
    };
    assert_eq!(waits(&hand), [4]);
    press(&mut hand, 0., &[Key::Enter]);
    assert!(waits(&hand).is_empty());
}

#[test]
fn each_answer_has_its_own_time() {
    let mut hand = hand();
    press(&mut hand, 0., &[Key::Digit(1), Key::Enter]);
    press(&mut hand, 5., &[Key::X, Key::Enter]);
    assert_eq!(hand.undoes(5.).unwrap().0, "the no to L3");
    press(&mut hand, 6., &[Key::Left]);
    assert_eq!(hand.asked(&world(6.)).unwrap().id, FILE);
    assert_eq!(hand.ready(FILE), Some(Ready::No), "it is prepared again");
    press(&mut hand, 6., &[Key::Left, Key::Left]);
    assert_eq!(hand.asked(&world(6.)).unwrap().id, DECISION);
    assert_eq!(hand.ready(DECISION), Some(Ready::Choice(0)));

    press(&mut hand, 10., &[Key::Enter]);
    press(&mut hand, 19., &[Key::Left]);
    assert!(hand.given(DECISION).is_some(), "its time is over");
    assert_eq!(hand.brake, None, "and it does not become a brake");
}

#[test]
fn a_begun_answer_stays_with_its_question() {
    let mut hand = hand();
    press(&mut hand, 0., &[Key::Down, Key::W]);
    write(&mut hand, "Ağaçlar için değil");
    assert_eq!(hand.field, Some(Field::Words(FILE)));
    hand.take(Pick::Ask(DECISION));
    press(&mut hand, 1., &[Key::Enter]);
    let given = hand.given(FILE).unwrap();
    assert_eq!(given.give, Give::Words("Ağaçlar için değil".into()));
    assert_eq!(hand.given(DECISION), None);
    press(&mut hand, 2., &[Key::Left]);
    assert_eq!(hand.words(FILE), "Ağaçlar için değil");
}

#[test]
fn a_new_question_does_not_take_the_paper_away() {
    let mut hand = hand();
    let mut early = world(0.);
    hand.open = Some(FILE);
    hand.settle(&early);
    assert_eq!(hand.asks(&early)[0].id, DECISION, "it stands first");
    assert_eq!(
        hand.asked(&early).unwrap().id,
        FILE,
        "and the other stays open"
    );
    early.clock = 3.;
    hand.settle(&early);
    assert_eq!(hand.open_ask(&early).unwrap().id, FILE);
}

#[test]
fn words_are_kept_when_the_question_goes_away() {
    let mut hand = in_mode(Mode::TypesWords);
    let ended = Brake {
        one: Some(3),
        notch: Notch::End,
    };
    let at = hand.at;
    hand.holds.set(ended, CAN, at, 0., &MODEL);
    hand.settle(&world(1.));
    assert_eq!(hand.field, None);
    assert!(hand.said(1.).unwrap().contains("Your words are kept"));
}

#[test]
fn nothing_is_sent_empty() {
    let mut hand = hand();
    press(&mut hand, 0., &[Key::W]);
    write(&mut hand, "  \n");
    press(&mut hand, 0., &[Key::Enter]);
    assert_eq!(hand.mode(&world(0.)), Mode::TypesWords);
    assert!(hand.said(0.).is_some() && hand.given.is_empty());
}

#[test]
fn the_brake_stays_until_the_brake_lets_go() {
    let mut hand = hand();
    let send = |notch| Effect::Send(Order::HoldAll(notch));
    let effects = press(&mut hand, 0., &[Key::P, Key::Left, Key::Enter]);
    assert_eq!(effects, [send(Some(Notch::AfterStep))]);
    press(
        &mut hand,
        1.,
        &[Key::Escape, Key::Down, Key::Enter, Key::Escape],
    );
    assert_eq!(hand.holds.all.unwrap().notch, Notch::AfterStep);
    let effects = press(&mut hand, 20., &[Key::P, Key::Enter]);
    assert_eq!(effects, [send(None)]);
    let effects = press(&mut hand, 21., &[Key::Left]);
    assert_eq!(
        effects,
        [send(Some(Notch::AfterStep))],
        "letting go is taken back"
    );
}

#[test]
fn one_work_is_ended_only_after_its_time() {
    let mut hand = hand();
    let keys = [
        Key::Down,
        Key::Down,
        Key::ShiftP,
        Key::Left,
        Key::Left,
        Key::Enter,
    ];
    assert_eq!(press(&mut hand, 0., &keys), []);
    assert!(hand.holds.ended(2, hand.at));
    let undone = &mut hand.clone();
    press(undone, 3., &[Key::Left]);
    assert!(!undone.holds.ended(2, undone.at) && undone.due(&world(20.)).is_empty());
    assert_eq!(hand.due(&world(8.)), [Order::End(2)]);
}

#[test]
fn a_time_is_typed_with_four_digits() {
    let mut hand = hand();
    let clock = crate::format::clock(MODEL.span().unwrap().0 + 700.);
    press(&mut hand, 0., &[Key::T]);
    hand.letter('x', &world(0.));
    assert!(matches!(
        &hand.field,
        Some(Field::Time { wrong: Some(_), .. })
    ));
    for digit in "2575".chars() {
        hand.letter(digit, &world(0.));
    }
    let Some(Field::Time { digits, wrong, .. }) = &hand.field else {
        panic!("a wrong time closes nothing");
    };
    assert_eq!(
        (&**digits, wrong.as_deref()),
        ("", Some("There is no 25:75."))
    );
    for digit in clock.chars().filter(char::is_ascii_digit) {
        hand.letter(digit, &world(0.));
    }
    assert_eq!(hand.mode(&world(0.)), Mode::Past);
    assert_eq!(crate::format::clock(hand.at), clock);
    press(&mut hand, 0., &[Key::Escape]);
    assert!(hand.follows);
}

#[test]
fn a_found_line_leads_to_its_second() {
    let mut hand = hand();
    press(&mut hand, 0., &[Key::F]);
    write(&mut hand, "def take_back");
    let effects = press(&mut hand, 0., &[Key::Enter]);
    let [Effect::Line(work, line)] = effects[..] else {
        panic!("{effects:?}");
    };
    let work = MODEL.find(work).unwrap();
    assert!(work.lines[line as usize].text.contains("take_back"));
    assert_eq!(hand.view, View::One(work.id));
    assert_eq!(hand.at, work.lines[line as usize].born + 1.);
}

#[test]
fn a_piece_is_taken_away_only_where_ork_has_tried() {
    let mut hand = in_mode(Mode::PieceOut);
    let work = MODEL.find(1).unwrap();
    assert_eq!(hand.piece(work).unwrap().fails, Vec::<String>::new());
    press(&mut hand, 0., &[Key::Down]);
    assert_eq!(hand.piece(work).unwrap().fails.len(), 2);
    assert!(hand.lifted);

    let mut model = Model::default();
    let events = [
        r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#,
        r#"{"k":"unit","t":2,"u":"L1/u1","is":"end","outcome":"ok"}"#,
    ];
    for event in events {
        model.take(serde_json::from_str(event).unwrap());
    }
    model.work(1).tell(Facts {
        merged: true,
        ended: Some(2.),
        ..Default::default()
    });
    let world = World {
        model: &model,
        end: 2.,
        ..world(0.)
    };
    let mut hand = Hand {
        at: 2.,
        ..Hand::default()
    };
    hand.open(1);
    hand.press(Key::X, &world);
    assert!(!hand.lifted);
    assert!(hand.said(0.).unwrap().starts_with("ork has not tried"));
}

#[test]
fn what_can_become_of_an_ended_work_depends_on_what_is_there() {
    let work = MODEL.find(4).unwrap();
    use Way::{Again, Branch, Close, GoOn};
    assert_eq!(ways(work, CAN), [GoOn, Again, Branch, Close]);
    let can = Can {
        go_on: false,
        ..CAN
    };
    assert_eq!(ways(work, can), [Again, Branch, Close]);

    let mut hand = in_mode(Mode::EndedReady);
    press(&mut hand, 0., &[Key::Enter]);
    assert_eq!(hand.way(4), Some(Again));
    assert_eq!(hand.due(&world(8.)), [Order::Way(4, Again)]);
}

#[test]
fn nothing_ends_before_ork_has_said_which_command_it_is() {
    let mut hand = in_mode(Mode::Silent);
    press(&mut hand, 0., &[Key::Right]);
    assert_eq!(hand.due(&world(0.)), [Order::AskCommand(5)]);
    assert_eq!(hand.due(&world(1.)), [], "it asks once");
    press(&mut hand, 1., &[Key::Enter]);
    assert_eq!(hand.mode(&world(1.)), Mode::SilentReady);
    hand.waits(5, waiting());
    press(&mut hand, 2., &[Key::Enter]);
    assert_eq!(hand.mode(&world(2.)), Mode::Rows);
}

#[test]
fn a_silent_command_ends_after_its_time_and_the_work_goes_on() {
    let mut hand = in_mode(Mode::SilentReady);
    let work = MODEL.find(5).unwrap();
    let act = say::silent(work, hand.at).unwrap().1;
    assert_eq!(hand.line_of(5, act), "make all", "as ork found it");
    press(&mut hand, 0., &[Key::Enter]);
    assert_eq!(hand.mode(&world(0.)), Mode::Rows, "nobody asks twice");
    assert_eq!(hand.due(&world(7.)), []);
    press(&mut hand, 7., &[Key::Left]);
    assert_eq!(hand.mode(&world(7.)), Mode::SilentReady);
    press(&mut hand, 7., &[Key::Enter]);
    assert_eq!(hand.due(&world(15.)), [Order::EndCommand(5, "then".into())]);
    assert_eq!(hand.due(&world(30.)), []);

    let old = World {
        can: Can {
            end_command: false,
            ..CAN
        },
        ..world(0.)
    };
    assert_eq!(
        in_mode(Mode::Silent).mode(&old),
        Mode::Rows,
        "ork cannot do it"
    );
}

#[test]
fn a_page_opened_in_a_trouble_leads_back_to_it() {
    let mut hand = in_mode(Mode::TroubleChosen);
    press(&mut hand, 0., &[Key::Enter]);
    assert_eq!(hand.view, View::One(5));
    assert_eq!(does(hand.mode(&world(0.)), Key::Escape), Do::Out);
    press(&mut hand, 0., &[Key::Escape]);
    assert_eq!(hand.mode(&world(0.)), Mode::TroubleGuarded);
    press(&mut hand, 9., &[Key::Enter]);
    assert_eq!(hand.mode(&world(9.)), Mode::TroubleGuarded, "→ comes first");
    let sent = press(&mut hand, 9., &[Key::Right, Key::Enter]);
    assert_eq!(sent, [Effect::Send(Order::Repair(Sort::Disk))]);
    assert_eq!(hand.mode(&world(9.)), Mode::Question);
}

#[test]
fn enter_for_something_else_does_not_repair_what_just_came() {
    let mut hand = in_mode(Mode::Rows);
    hand.chosen = None;
    hand.trouble = trouble(Sort::Login);
    assert_eq!(press(&mut hand, 5., &[Key::Enter]), []);
    assert_eq!(press(&mut hand, 5.7, &[Key::Enter]), []);
    assert_eq!(hand.mode(&world(5.7)), Mode::Trouble);
    press(&mut hand, 5.9, &[Key::Enter]);
    assert_eq!(hand.trouble, None);
}

#[test]
fn what_was_found_is_shown_until_time_moves() {
    let mut hand = in_mode(Mode::TypesFind);
    press(&mut hand, 1., &[Key::Up, Key::Enter]);
    let View::One(work) = hand.view else {
        panic!("a work is open");
    };
    assert_eq!(hand.hit(work).map(|hit| hit.work), Some(work));
    assert_eq!(hand.hit(work + 1), None);
    hand.now(&world(1.));
    assert_eq!(hand.hit(work), None);
}

#[test]
fn a_digit_chooses_a_step_of_the_brake() {
    let mut hand = in_mode(Mode::Brake);
    let notch = |hand: &Hand| hand.brake.unwrap().notch;
    for (digit, step) in [(3, Notch::Now), (2, Notch::AfterStep), (1, Notch::NoNew)] {
        press(&mut hand, 1., &[Key::Digit(digit)]);
        assert_eq!(notch(&hand), step);
    }
    press(&mut hand, 1., &[Key::Digit(4)]);
    assert_eq!(notch(&hand), Notch::NoNew, "nothing is stopped");
    press(&mut hand, 1., &[Key::Enter, Key::P]);
    press(&mut hand, 9., &[Key::Digit(3), Key::Digit(4)]);
    assert_eq!(notch(&hand), Notch::GoOn);
}

#[test]
fn a_work_that_merges_while_its_stop_is_asked_is_left_alone() {
    let mut hand = in_mode(Mode::Rows);
    let merged = MODEL.works.iter().find(|w| w.merged(hand.at)).unwrap();
    hand.brake = Some(Brake::open(Some(merged.id), &hand.holds));
    hand.settle(&world(1.));
    assert_eq!((hand.brake, hand.said(1.)), (None, Some("It is merged.")));
}

#[test]
fn whoever_comes_back_after_an_hour_sees_the_day() {
    let end = world(0.).end;
    let came = |left: Time, before: Hand| {
        let mut hand = before;
        hand.came_back(left, true, &world(0.));
        hand.view
    };
    assert_eq!(
        came(end - 3500., hand()),
        View::All,
        "he was away for a moment"
    );
    assert_eq!(came(end - 86_400., hand()), View::Day);
    let page = in_mode(Mode::Work);
    assert_eq!(
        came(end - 86_400., page),
        View::One(2),
        "he reads something"
    );
}

#[test]
fn a_refused_answer_stands_again() {
    let mut hand = hand();
    press(&mut hand, 0., &[Key::Digit(2), Key::Enter]);
    hand.refused(Some(3), "L3 has moved on.", &world(9.));
    assert_eq!(hand.ready(DECISION), Some(Ready::Choice(1)));
    assert_eq!(hand.said(9.), Some("L3 has moved on."));
}

#[test]
fn the_way_back_is_a_film_that_any_key_ends() {
    let left = world(0.).end - 86_400.;
    let came = |moves| {
        let mut hand = hand();
        hand.came_back(left, moves, &world(0.));
        hand
    };
    assert_eq!(came(false).film, None, "he wants no motion");
    let mut hand = came(true);
    hand.settle(&world(3.9));
    assert_eq!(hand.mode(&world(3.9)), Mode::ComingBack);
    let mut late = hand.clone();
    late.settle(&world(4.));
    assert_eq!((late.film, late.view), (None, View::Day));
    press(&mut hand, 3.9, &[Key::Right]);
    assert_eq!(hand.film, None);
    assert!(hand.ready(DECISION).is_some(), "the question was there");
}

#[test]
fn new_work_goes_out_after_its_time_and_comes_back_into_its_field() {
    let mut hand = hand();
    let sent = press(&mut hand, 1., &[Key::N]);
    let asks_where = Effect::Send(Order::WhereTo("library".into()));
    assert_eq!(sent, [Effect::Write(String::new()), asks_where]);
    write(&mut hand, "Print the shelves too");
    press(&mut hand, 2., &[Key::Down, Key::Enter]);
    assert_eq!(hand.field, None);
    assert_eq!(hand.new_works().len(), 1);
    assert_eq!(hand.due(&world(9.)), []);
    let words = press(&mut hand, 9., &[Key::Left]);
    assert!(words.contains(&Effect::Write("Print the shelves too".into())));
    assert_eq!(hand.new_works(), []);
    press(&mut hand, 10., &[Key::Enter]);
    let orders = hand.due(&world(18.));
    let [Order::New(new)] = &orders[..] else {
        panic!("it goes out: {orders:?}");
    };
    assert_eq!((&*new.job, new.issue()), ("web", None));

    let mut chosen = hand.clone();
    chosen.take(Pick::Work(new.id));
    assert!(chosen.is_at_ork(new.id));
    hand.refused(Some(new.id), "GitHub cannot be reached.", &world(19.));
    let (words, bad) = hand.new_works()[0].status(19.);
    assert!(bad && words.starts_with("GitHub cannot"), "{words}");
    assert_eq!(hand.field, None, "no field takes his keys");
    let again = press(&mut hand, 20., &[Key::N]);
    assert!(again.contains(&Effect::Write("Print the shelves too".into())));
}

#[test]
fn a_work_leaves_the_queue_after_its_time_unless_it_has_begun() {
    let mut hand = in_mode(Mode::QueuedReady);
    press(&mut hand, 1., &[Key::Enter]);
    assert!(!hand.is_queued(QUEUED, &MODEL));
    assert_eq!(hand.due(&world(9.)), [Order::End(QUEUED)]);

    let mut hand = in_mode(Mode::QueuedReady);
    let mut model = model();
    model.work(QUEUED).tell(Facts::default());
    let world = World {
        model: &model,
        ..world(1.)
    };
    hand.settle(&world);
    assert_eq!(hand.said(1.), Some("It has started."));
    assert!(!hand.goes_out(QUEUED));
}
