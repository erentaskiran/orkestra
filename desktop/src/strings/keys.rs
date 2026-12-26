//! Every state of the window and what each key does in it. One key has one meaning: `→` allows and only
//! prepares, `Enter` does it or goes in, `←` takes back, `Esc` leaves and never changes what the agents
//! do. The compiler sees to it that no cell is empty.

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Key {
    Right,
    Left,
    Enter,
    Escape,
    Up,
    Down,
    Space,
    P,
    ShiftP,
    ShiftRight,
    X,
    /// 1 to 4.
    Digit(usize),
    W,
    Dot,
    N,
    F,
    T,
    D,
    PageUp,
    PageDown,
    Help,
}

impl Key {
    #[cfg(any(test, feature = "measure"))]
    pub const ALL: [Self; 21] = [
        Self::Right,
        Self::Left,
        Self::Enter,
        Self::Escape,
        Self::Up,
        Self::Down,
        Self::Space,
        Self::P,
        Self::ShiftP,
        Self::ShiftRight,
        Self::X,
        Self::Digit(1),
        Self::W,
        Self::Dot,
        Self::N,
        Self::F,
        Self::T,
        Self::D,
        Self::PageUp,
        Self::PageDown,
        Self::Help,
    ];

    /// The key by the name that the window system gives it.
    pub fn of(name: &str, letter: Option<&str>, shift: bool) -> Option<Self> {
        Some(match (name, shift) {
            ("right", true) => Self::ShiftRight,
            ("right", false) => Self::Right,
            ("left", _) => Self::Left,
            ("enter", _) => Self::Enter,
            ("escape", _) => Self::Escape,
            ("up", _) => Self::Up,
            ("down" | "tab", _) => Self::Down,
            ("space", _) => Self::Space,
            ("pageup", _) => Self::PageUp,
            ("pagedown", _) => Self::PageDown,
            ("p", true) => Self::ShiftP,
            ("p", false) => Self::P,
            ("x", _) => Self::X,
            ("w", _) => Self::W,
            ("n", _) => Self::N,
            ("f", _) => Self::F,
            ("t", _) => Self::T,
            ("d", _) => Self::D,
            ("f1", _) => Self::Help,
            // On other keyboards these stand on other keys.
            _ => match letter? {
                "?" => Self::Help,
                "/" => Self::F,
                "." => Self::Dot,
                digit @ ("1" | "2" | "3" | "4") => Self::Digit(digit.parse().ok()?),
                _ => return None,
            },
        })
    }

    /// As it is drawn.
    pub fn sign(self) -> &'static str {
        match self {
            Self::Right => "→",
            Self::Left => "←",
            Self::Enter => "Enter",
            Self::Escape => "Esc",
            Self::Up => "↑",
            Self::Down => "↓",
            Self::Space => "Space",
            Self::P => "p",
            Self::ShiftP => "Shift p",
            Self::ShiftRight => "Shift →",
            Self::X => "x",
            Self::Digit(digit) => ["1", "2", "3", "4"][digit - 1],
            Self::W => "w",
            Self::Dot => ".",
            Self::N => "n",
            Self::F => "f",
            Self::T => "t",
            Self::D => "d",
            Self::PageUp => "PgUp",
            Self::PageDown => "PgDn",
            Self::Help => "?",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Mode {
    Rows,
    /// The command of the work under the hand has given no sign for long.
    Silent,
    /// The end of that command is prepared.
    SilentReady,
    /// The same two in the page of the work.
    SilentPage,
    SilentPageReady,
    Question,
    /// An answer is prepared.
    QuestionReady,
    QuestionPage,
    QuestionPageReady,
    Work,
    Ended,
    EndedReady,
    Merged,
    /// A piece of it is taken away.
    PieceOut,
    Change,
    /// The whole change of a work that cannot be stopped: it is over, in the past, or asks.
    ChangeStill,
    Day,
    Weeks,
    Past,
    PastPage,
    Brake,
    TypesFind,
    TypesTime,
    TypesWords,
    Sheet,
    /// Everything stands still in the main view until something is repaired.
    Trouble,
    /// Its repair cannot be taken back, so it has two steps like every other act.
    TroubleGuarded,
    TroubleReady,
    TroubleChosen,
    /// Something is to be repaired, and the works go on.
    TroubleBeside,
    /// The work under the hand has not begun yet, and its way out of the queue is prepared.
    Queued,
    QueuedReady,
    TypesNew,
    /// A line on a page of the start or of ork itself.
    TypesLine,
    /// The way to the first work: he chooses, a command runs, and ork can begin.
    First,
    FirstRuns,
    FirstReady,
    /// The page of ork itself, or what is told about a work. SPEC.md does not have them.
    Itself,
    /// The works become their pictures.
    ComingBack,
}

impl Mode {
    /// Enter would do something now that was only prepared.
    pub fn is_prepared(self) -> bool {
        matches!(
            self,
            Self::SilentReady
                | Self::SilentPageReady
                | Self::QuestionReady
                | Self::QuestionPageReady
                | Self::EndedReady
                | Self::TroubleReady
                | Self::QueuedReady
                | Self::Brake
        )
    }

    #[cfg(test)]
    pub const ALL: [Self; 39] = [
        Self::Rows,
        Self::Silent,
        Self::SilentReady,
        Self::SilentPage,
        Self::SilentPageReady,
        Self::Question,
        Self::QuestionReady,
        Self::QuestionPage,
        Self::QuestionPageReady,
        Self::Work,
        Self::Ended,
        Self::EndedReady,
        Self::Merged,
        Self::PieceOut,
        Self::Change,
        Self::ChangeStill,
        Self::Day,
        Self::Weeks,
        Self::Past,
        Self::PastPage,
        Self::Brake,
        Self::TypesFind,
        Self::TypesTime,
        Self::TypesWords,
        Self::Sheet,
        Self::Trouble,
        Self::TroubleGuarded,
        Self::TroubleReady,
        Self::TroubleChosen,
        Self::TroubleBeside,
        Self::Queued,
        Self::QueuedReady,
        Self::TypesNew,
        Self::TypesLine,
        Self::First,
        Self::FirstRuns,
        Self::FirstReady,
        Self::Itself,
        Self::ComingBack,
    ];
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Do {
    /// Why the key does nothing here.
    Nothing(&'static str),
    /// What the key will do one day, said in the window.
    Later(&'static str),
    /// It is a letter of what the user types.
    Letter,
    Undo,
    Enter,
    Out,
    Now,
    Up,
    Down,
    LinesUp,
    LinesDown,
    Page,
    NextFile,
    Yes,
    YesForAll,
    No,
    Choose,
    Unready,
    Commit,
    Words,
    Others,
    WayUp,
    WayDown,
    Lift,
    PutBack,
    PieceUp,
    PieceDown,
    Brake,
    BrakeOne,
    Weaker,
    Stronger,
    Notch,
    BrakeNow,
    BrakeLeave,
    Find,
    Time,
    Day,
    Weeks,
    Before,
    After,
    Play,
    Sheet,
    SheetOut,
    FieldOut,
    FieldEnter,
    FoundUp,
    FoundDown,
    DayBefore,
    DayAfter,
    Repair,
    New,
    ProjectUp,
    ProjectDown,
    OutOfQueue,
    PartUp,
    PartDown,
    PartEnter,
    PartOut,
    FilmOut,
    /// Ends it, and acts on the question that is drawn already.
    FilmAct,
}

use Do::Nothing;

pub fn does(mode: Mode, key: Key) -> Do {
    match mode {
        Mode::Rows => anywhere(key),
        Mode::Silent => match key {
            Key::Right => Do::Yes,
            _ => anywhere(key),
        },
        Mode::SilentReady => match key {
            Key::Right => Nothing("it is prepared"),
            Key::Left | Key::Escape => Do::Unready,
            Key::Enter => Do::Commit,
            _ => anywhere(key),
        },
        Mode::SilentPage => match key {
            Key::Right => Do::Yes,
            _ => does(Mode::Work, key),
        },
        Mode::SilentPageReady => match key {
            Key::Up | Key::Down | Key::P | Key::ShiftP => does(Mode::Work, key),
            _ => does(Mode::SilentReady, key),
        },
        Mode::Question => match key {
            Key::Right => Do::Yes,
            Key::X => Do::No,
            Key::Digit(_) => Do::Choose,
            Key::W => Do::Words,
            Key::Dot => Do::Others,
            Key::ShiftRight => Do::YesForAll,
            _ => anywhere(key),
        },
        Mode::QuestionReady => match key {
            Key::Left | Key::Escape => Do::Unready,
            Key::Enter => Do::Commit,
            _ => does(Mode::Question, key),
        },
        Mode::QuestionPage => match key {
            Key::Up => Do::LinesUp,
            Key::Down => Do::LinesDown,
            Key::P | Key::ShiftP => Nothing("it already waits for his answer"),
            _ => does(Mode::Question, key),
        },
        Mode::QuestionPageReady => match key {
            Key::Left | Key::Enter | Key::Escape => does(Mode::QuestionReady, key),
            _ => does(Mode::QuestionPage, key),
        },
        Mode::Work => match key {
            Key::Up => Do::LinesUp,
            Key::Down => Do::LinesDown,
            Key::P | Key::ShiftP => Do::BrakeOne,
            _ => anywhere(key),
        },
        Mode::Ended => match key {
            Key::Right => Do::Yes,
            Key::Digit(_) => Do::Choose,
            Key::Up => Do::WayUp,
            Key::Down => Do::WayDown,
            Key::P | Key::ShiftP => Nothing("it has ended"),
            _ => anywhere(key),
        },
        Mode::EndedReady => match key {
            Key::Left | Key::Escape => Do::Unready,
            Key::Enter => Do::Commit,
            _ => does(Mode::Ended, key),
        },
        Mode::Merged => match key {
            Key::Right => Nothing("it is all in"),
            Key::X => Do::Lift,
            Key::Up => Do::PieceUp,
            Key::Down => Do::PieceDown,
            Key::P | Key::ShiftP => Nothing("it is merged"),
            _ => anywhere(key),
        },
        Mode::PieceOut => match key {
            Key::Right | Key::Left | Key::Escape => Do::PutBack,
            Key::X => Nothing("it is out"),
            _ => does(Mode::Merged, key),
        },
        Mode::Change => match key {
            Key::Space => Do::Page,
            Key::Enter => Do::NextFile,
            _ => does(Mode::Work, key),
        },
        Mode::ChangeStill => match key {
            Key::P | Key::ShiftP => Nothing("it does not run"),
            _ => does(Mode::Change, key),
        },
        Mode::Day => match key {
            Key::D => Do::Weeks,
            _ => anywhere(key),
        },
        Mode::Weeks => match key {
            Key::Enter => Nothing("what is known of this day stands right"),
            Key::ShiftP => Nothing("no work is chosen"),
            _ => anywhere(key),
        },
        Mode::Past => match key {
            Key::Left => Nothing("the past cannot be changed"),
            Key::Escape => Do::Now,
            Key::Space => Do::Play,
            Key::PageDown => Do::After,
            Key::P | Key::ShiftP => Nothing("the past cannot be stopped"),
            _ => anywhere(key),
        },
        Mode::PastPage => match key {
            Key::Up => Do::LinesUp,
            Key::Down => Do::LinesDown,
            _ => does(Mode::Past, key),
        },
        Mode::Brake => match key {
            Key::Right => Do::Weaker,
            Key::Left => Do::Stronger,
            Key::Enter => Do::BrakeNow,
            Key::Escape | Key::P | Key::ShiftP => Do::BrakeLeave,
            Key::Digit(_) => Do::Notch,
            Key::F => Do::Find,
            Key::T => Do::Time,
            Key::D => Do::Day,
            Key::N => Do::New,
            Key::Help => Do::Sheet,
            Key::Up
            | Key::Down
            | Key::Space
            | Key::ShiftRight
            | Key::X
            | Key::W
            | Key::Dot
            | Key::PageUp
            | Key::PageDown => Nothing("the brake is open"),
        },
        Mode::TypesFind => match key {
            Key::Up => Do::FoundUp,
            Key::Down => Do::FoundDown,
            _ => typing(key),
        },
        Mode::TypesTime => match key {
            Key::Up => Do::DayBefore,
            Key::Down => Do::DayAfter,
            _ => typing(key),
        },
        Mode::TypesNew => match key {
            Key::Up => Do::ProjectUp,
            Key::Down => Do::ProjectDown,
            _ => typing(key),
        },
        Mode::TypesWords | Mode::TypesLine => typing(key),
        Mode::Queued => match key {
            Key::Enter => Nothing("it has no page yet"),
            Key::X => Do::OutOfQueue,
            _ => anywhere(key),
        },
        Mode::QueuedReady => match key {
            Key::Left | Key::Escape => Do::Unready,
            Key::Enter => Do::Commit,
            Key::X => Nothing("it is prepared"),
            _ => anywhere(key),
        },
        Mode::First => match key {
            Key::Up => Do::PartUp,
            Key::Down => Do::PartDown,
            Key::Enter => Do::PartEnter,
            _ => Nothing("ork has no project yet"),
        },
        Mode::FirstRuns => match key {
            Key::Escape => Do::PartOut,
            _ => Nothing("a command runs"),
        },
        Mode::FirstReady => match key {
            Key::Enter | Key::N => Do::New,
            Key::Escape => Do::PartOut,
            _ => Nothing("there is no work yet"),
        },
        Mode::Itself => match key {
            Key::Escape => Do::PartOut,
            _ => does(Mode::First, key),
        },
        Mode::ComingBack => match key {
            Key::Right | Key::ShiftRight | Key::X | Key::Digit(_) | Key::W | Key::Dot => {
                Do::FilmAct
            }
            _ => Do::FilmOut,
        },
        Mode::Sheet => Do::SheetOut,
        Mode::Trouble => match key {
            Key::P | Key::ShiftP => Nothing("all stands still"),
            _ => does(Mode::TroubleBeside, key),
        },
        Mode::TroubleGuarded => match key {
            Key::Right => Do::Yes,
            Key::Enter => Do::Later("→ first. What it deletes does not come back."),
            _ => does(Mode::Trouble, key),
        },
        Mode::TroubleReady => match key {
            Key::Right => Nothing("it is prepared"),
            Key::Left | Key::Escape => Do::Unready,
            _ => does(Mode::Trouble, key),
        },
        Mode::TroubleChosen => match key {
            Key::P | Key::ShiftP => Nothing("all stands still"),
            _ => anywhere(key),
        },
        Mode::TroubleBeside => match key {
            Key::Enter => Do::Repair,
            Key::Escape => Nothing("it cannot be closed, it has to be repaired"),
            _ => anywhere(key),
        },
    }
}

/// What a key means where a mode says nothing else.
fn anywhere(key: Key) -> Do {
    match key {
        Key::Left => Do::Undo,
        Key::Enter => Do::Enter,
        Key::Escape => Do::Out,
        Key::Up => Do::Up,
        Key::Down => Do::Down,
        Key::P => Do::Brake,
        Key::ShiftP => Do::BrakeOne,
        Key::F => Do::Find,
        Key::T => Do::Time,
        Key::D => Do::Day,
        Key::N => Do::New,
        Key::PageUp => Do::Before,
        Key::Help => Do::Sheet,
        Key::Space => Nothing("time runs"),
        Key::PageDown => Nothing("this is now"),
        Key::Right | Key::ShiftRight | Key::X | Key::Digit(_) | Key::W | Key::Dot => {
            Nothing("nothing is asked here")
        }
    }
}

fn typing(key: Key) -> Do {
    match key {
        Key::Enter => Do::FieldEnter,
        Key::Escape => Do::FieldOut,
        // They move the cursor of the field.
        Key::Right
        | Key::Left
        | Key::ShiftRight
        | Key::Up
        | Key::Down
        | Key::PageUp
        | Key::PageDown => Nothing("he types"),
        Key::Space
        | Key::P
        | Key::ShiftP
        | Key::X
        | Key::Digit(_)
        | Key::W
        | Key::Dot
        | Key::N
        | Key::F
        | Key::T
        | Key::D
        | Key::Help => Do::Letter,
    }
}

/// The sheet with the keys: what each does, in the fewest words.
pub const SHEET: [(&str, &str); 20] = [
    ("→", "yes, allow: prepares the answer"),
    ("Enter", "do it; or go in"),
    ("←", "take back: what is prepared, or your last act for 8 s"),
    ("Esc", "back; never changes what the agents do"),
    ("↑ ↓", "choose; in a work: scroll"),
    ("x", "no; in a merged work: without this piece"),
    ("1 2 3 4", "choose an answer, or a step of the pause"),
    ("w", "answer in your own words"),
    (".", "who else met this"),
    ("Shift →", "allow for all works"),
    ("p", "pause or stop all; Shift p: only the chosen work"),
    ("n", "new work"),
    ("f", "find"),
    ("d", "the day; again: two weeks"),
    ("t", "go to a time"),
    ("PgUp PgDn", "the event before, the next event"),
    ("Space", "in the past: play, stop"),
    ("Ctrl+I", "in a work: what it was told, and its steps"),
    ("Ctrl+K", "ork itself: login, runner, projects, colours"),
    ("?", "these keys"),
];

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_key_has_one_meaning() {
        for mode in Mode::ALL {
            if matches!(mode, Mode::Sheet) {
                continue;
            }
            let at = |key| does(mode, key);
            assert!(
                matches!(
                    at(Key::Escape),
                    Do::Out
                        | Do::Now
                        | Do::Unready
                        | Do::PutBack
                        | Do::BrakeLeave
                        | Do::FieldOut
                        | Do::PartOut
                        | Do::FilmOut
                        | Nothing(_)
                ),
                "Esc only leaves: {mode:?}"
            );
            assert!(
                matches!(
                    at(Key::Right),
                    Do::Yes | Do::Weaker | Do::PutBack | Do::FilmAct | Nothing(_)
                ),
                "→ makes nothing true: {mode:?}"
            );
            assert!(
                matches!(
                    at(Key::Left),
                    Do::Undo | Do::Unready | Do::PutBack | Do::Stronger | Do::FilmOut | Nothing(_)
                ),
                "← never brakes outside of the brake: {mode:?}"
            );
            let ready = matches!(
                mode,
                Mode::QuestionReady
                    | Mode::QuestionPageReady
                    | Mode::EndedReady
                    | Mode::SilentReady
                    | Mode::SilentPageReady
                    | Mode::QueuedReady
            );
            for key in Key::ALL {
                let commits = at(key) == Do::Commit;
                assert_eq!(commits, ready && key == Key::Enter, "{mode:?} {key:?}");
            }
        }
    }

    /// What SPEC.md says of the keys: its words for a state, and there only what differs from the rows.
    const SPEC: [(Mode, &str); 39] = [
        (Mode::Rows, ""),
        (Mode::Silent, "→ yes"),
        (
            Mode::SilentReady,
            "→ none, ← unprepare, Enter commit, Esc unprepare",
        ),
        (
            Mode::SilentPage,
            "→ yes, ↑ lensUp, ↓ lensDown, p pauseOne, Shiftp pauseOne",
        ),
        (
            Mode::SilentPageReady,
            "→ none, ← unprepare, Enter commit, Esc unprepare, ↑ lensUp, ↓ lensDown, p pauseOne, Shiftp pauseOne",
        ),
        (
            Mode::Question,
            "→ yes, x no, 1 opt, w words, . who, Shift→ yesAll",
        ),
        (
            Mode::QuestionReady,
            "→ yes, x no, 1 opt, w words, . who, Shift→ yesAll, ← unprepare, Enter commit, Esc unprepare",
        ),
        (
            Mode::QuestionPage,
            "→ yes, x no, 1 opt, w words, . who, Shift→ yesAll, ↑ lensUp, ↓ lensDown, p none, Shiftp none",
        ),
        (
            Mode::QuestionPageReady,
            "→ yes, x no, 1 opt, w words, . who, Shift→ yesAll, ← unprepare, Enter commit, Esc unprepare, \
             ↑ lensUp, ↓ lensDown, p none, Shiftp none",
        ),
        (
            Mode::Work,
            "↑ lensUp, ↓ lensDown, p pauseOne, Shiftp pauseOne",
        ),
        (
            Mode::Ended,
            "→ yes, 1 opt, ↑ wayUp, ↓ wayDown, p none, Shiftp none",
        ),
        (
            Mode::EndedReady,
            "→ yes, 1 opt, ↑ wayUp, ↓ wayDown, p none, Shiftp none, ← unprepare, Enter commit, Esc unprepare",
        ),
        (
            Mode::Merged,
            "x lift, ↑ pieceUp, ↓ pieceDown, p none, Shiftp none",
        ),
        (
            Mode::PieceOut,
            "→ putBack, ← putBack, Esc putBack, ↑ pieceUp, ↓ pieceDown, p none, Shiftp none",
        ),
        (
            Mode::Change,
            "↑ lensUp, ↓ lensDown, Space page, Enter nextFile, p pauseOne, Shiftp pauseOne",
        ),
        (
            Mode::ChangeStill,
            "↑ lensUp, ↓ lensDown, Space page, Enter nextFile, p none, Shiftp none",
        ),
        (Mode::Day, "d weeks"),
        (Mode::Weeks, "Enter none, Shiftp none"),
        (
            Mode::Past,
            "← none, Esc now, Space play, PgDn after, p none, Shiftp none",
        ),
        (
            Mode::PastPage,
            "← none, Esc now, Space play, PgDn after, p none, Shiftp none, ↑ lensUp, ↓ lensDown",
        ),
        (
            Mode::Brake,
            "→ pauseLess, ← pauseMore, Enter pauseDo, Esc pauseOut, ↑ none, ↓ none, p pauseOut, Shiftp pauseOut, 1 pauseStep, PgUp none",
        ),
        (Mode::TypesFind, "types, ↑ foundUp, ↓ foundDown"),
        (Mode::TypesTime, "types, ↑ dayBack, ↓ dayOn"),
        (Mode::TypesWords, "types"),
        (Mode::Sheet, "closes"),
        (Mode::Trouble, "Enter repair, Esc none, p none, Shiftp none"),
        (
            Mode::TroubleGuarded,
            "→ yes, Enter → first. What it deletes does not come back., Esc none, p none, Shiftp none",
        ),
        (
            Mode::TroubleReady,
            "→ none, ← unprepare, Enter repair, Esc unprepare, p none, Shiftp none",
        ),
        (Mode::TroubleChosen, "p none, Shiftp none"),
        (Mode::TroubleBeside, "Enter repair, Esc none"),
        (Mode::Queued, "Enter none, x prepareOut"),
        (
            Mode::QueuedReady,
            "← unprepare, Enter commit, Esc unprepare, x none",
        ),
        (Mode::TypesNew, "types, ↑ projectUp, ↓ projectDown"),
        (Mode::TypesLine, "types"),
        (
            Mode::First,
            "nothing, Enter firstDo, ↑ firstUp, ↓ firstDown",
        ),
        (Mode::FirstRuns, "nothing, Esc firstOut"),
        (Mode::FirstReady, "nothing, Enter new, n new, Esc firstOut"),
        (
            Mode::Itself,
            "nothing, Enter firstDo, ↑ firstUp, ↓ firstDown, Esc firstOut",
        ),
        (
            Mode::ComingBack,
            "film, → filmAct, Shift→ filmAct, x filmAct, 1 filmAct, w filmAct, . filmAct",
        ),
    ];

    const ROWS: &str = "→ none, ← undo, Enter enter, Esc out, ↑ up, ↓ down, Space none, p pause, \
                        Shiftp pauseOne, Shift→ none, x none, 1 none, w none, . none, n new, f find, \
                        t time, d day, PgUp before, PgDn none, ? sheet";
    const TYPES: &str = "→ none, ← none, Enter fieldEnter, Esc fieldOut, ↑ none, ↓ none, Space type, \
                         p type, Shiftp type, Shift→ none, x type, 1 type, w type, . type, n type, \
                         f type, t type, d type, PgUp none, PgDn none, ? type";

    fn in_spec(what: Do) -> &'static str {
        match what {
            Nothing(_) => "none",
            Do::Later(words) => words,
            Do::Letter => "type",
            Do::Undo => "undo",
            Do::Enter => "enter",
            Do::Out => "out",
            Do::Now => "now",
            Do::Up => "up",
            Do::Down => "down",
            Do::LinesUp => "lensUp",
            Do::LinesDown => "lensDown",
            Do::Page => "page",
            Do::NextFile => "nextFile",
            Do::Yes => "yes",
            Do::YesForAll => "yesAll",
            Do::No => "no",
            Do::Choose => "opt",
            Do::Unready => "unprepare",
            Do::Commit => "commit",
            Do::Words => "words",
            Do::Others => "who",
            Do::WayUp => "wayUp",
            Do::WayDown => "wayDown",
            Do::Lift => "lift",
            Do::PutBack => "putBack",
            Do::PieceUp => "pieceUp",
            Do::PieceDown => "pieceDown",
            Do::Brake => "pause",
            Do::BrakeOne => "pauseOne",
            Do::Weaker => "pauseLess",
            Do::Stronger => "pauseMore",
            Do::Notch => "pauseStep",
            Do::BrakeNow => "pauseDo",
            Do::BrakeLeave => "pauseOut",
            Do::Find => "find",
            Do::Time => "time",
            Do::Day => "day",
            Do::Weeks => "weeks",
            Do::Before => "before",
            Do::After => "after",
            Do::Play => "play",
            Do::Sheet => "sheet",
            Do::SheetOut => "closes",
            Do::FieldOut => "fieldOut",
            Do::FieldEnter => "fieldEnter",
            Do::FoundUp => "foundUp",
            Do::FoundDown => "foundDown",
            Do::DayBefore => "dayBack",
            Do::DayAfter => "dayOn",
            Do::Repair => "repair",
            Do::New => "new",
            Do::ProjectUp => "projectUp",
            Do::ProjectDown => "projectDown",
            Do::OutOfQueue => "prepareOut",
            Do::PartUp => "firstUp",
            Do::PartDown => "firstDown",
            Do::PartEnter => "firstDo",
            Do::PartOut => "firstOut",
            Do::FilmOut => "filmOut",
            Do::FilmAct => "filmAct",
        }
    }

    #[test]
    fn every_cell_is_the_one_of_the_spec() {
        assert_eq!(SPEC.map(|(mode, _)| mode), Mode::ALL);
        for (mode, differs) in SPEC {
            for key in Key::ALL {
                let sign = key.sign().replace("Shift ", "Shift");
                let cell = |row: &'static str| {
                    let cells = row.split(", ").filter_map(|c| c.trim().split_once(' '));
                    let mut mine = cells.filter(|(k, _)| *k == sign).map(|(_, act)| act);
                    mine.next()
                };
                let base = if differs.starts_with("types") {
                    TYPES
                } else {
                    ROWS
                };
                let first = differs.split(", ").next();
                let want = match first {
                    Some("closes") => Some("closes"),
                    Some("nothing") => cell(differs).or(Some("none")),
                    Some("film") => cell(differs).or(Some("filmOut")),
                    _ => cell(differs).or(cell(base)),
                };
                assert_eq!(Some(in_spec(does(mode, key))), want, "{mode:?} {key:?}");
            }
        }
    }

    #[test]
    fn a_key_is_known_by_what_stands_on_it() {
        assert_eq!(Key::of("7", Some("/"), true), Some(Key::F));
        assert_eq!(Key::of("*", Some("?"), true), Some(Key::Help));
        assert_eq!(Key::of("p", Some("P"), true), Some(Key::ShiftP));
        assert_eq!(Key::of("3", Some("3"), false), Some(Key::Digit(3)));
        assert_eq!(Key::of("5", Some("5"), false), None);
        assert_eq!(Key::Digit(3).sign(), "3");
    }
}
