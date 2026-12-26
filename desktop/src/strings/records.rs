//! Reads what ork has kept of a work, when somebody opens it: what changed and what proves it.
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::thread;

use super::client::Find;
use crate::model::Record;
use crate::ork::{self, Call, READ_LIMIT, Trouble};
use crate::wire::record::{diff_call, loose_call, record, result_call};

/// Ends when nobody asks any more. An ork that is `too_old` is not asked until somebody takes that back.
pub fn read(find: Find, too_old: Arc<AtomicBool>) -> (Sender<u32>, Receiver<(u32, Record)>) {
    let (ask, asked) = channel();
    let (tell, told) = channel();
    thread::spawn(move || {
        for id in asked {
            if too_old.load(Relaxed) {
                continue;
            }
            let Ok(program) = find() else {
                continue;
            };
            match look(&program, id) {
                Ok(record) => tell.send((id, record)).unwrap_or_default(),
                Err(Trouble::OldOrk) => too_old.store(true, Relaxed),
                // The page says less, and asks again when the work has moved.
                Err(_) => {}
            }
        }
    });
    (ask, told)
}

fn look(program: &Path, id: u32) -> Result<Record, Trouble> {
    let ask = |call: Call| ork::read_with(program, &call, READ_LIMIT);
    let result = ask(result_call(id))?;
    let (diff, loose) = (ask(diff_call(id)).ok(), ask(loose_call(id)).ok());
    record(&result, diff.as_deref(), loose.as_deref())
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;
    use crate::ork::tests::Fake;

    type Reader = (Sender<u32>, Receiver<(u32, Record)>, Arc<AtomicBool>);

    fn reader(name: &str, script: &str) -> (Fake, Reader) {
        let fake = Fake::new(name, script);
        let program = fake.program();
        let too_old = Arc::<AtomicBool>::default();
        let (ask, told) = read(Arc::new(move || Ok(program.clone())), too_old.clone());
        (fake, (ask, told, too_old))
    }

    const LONG: Duration = Duration::from_secs(10);

    #[test]
    fn an_ork_without_loose_still_shows_the_change() {
        let script = r#"case "$*" in
            "result L7") echo '{"format":1,"files":[{"path":"a.py","added":1,"deleted":0}]}';;
            "diff L7") echo '{"format":1,"diff":"diff --git","missing":0}';;
            *) echo "ork: error: argument cmd: invalid choice: '$1'" >&2; exit 2;;
            esac"#;
        let (_fake, (ask, told, _)) = reader("records-some", script);
        ask.send(7).unwrap();
        let (id, record) = told.recv_timeout(LONG).unwrap();
        assert_eq!((id, record.files.len()), (7, 1));
        assert!(record.patch.is_some() && record.pieces.is_empty());
    }

    #[test]
    fn an_older_ork_is_asked_only_once() {
        let script = r#"d="$(dirname "$0")"; echo "$*" >> "$d/asked"
            [ -e "$d/new" ] || { echo 'invalid choice' >&2; exit 2; }
            [ "$1" = result ] && echo '{"format":1,"files":[]}'"#;
        let (fake, (ask, told, too_old)) = reader("records-old", script);
        ask.send(7).unwrap();
        while !too_old.load(Relaxed) {
            thread::sleep(Duration::from_millis(5));
        }
        ask.send(8).unwrap();
        std::fs::write(fake.0.join("new"), "").unwrap();
        assert!(told.recv_timeout(Duration::from_millis(200)).is_err());
        let asked = std::fs::read_to_string(fake.0.join("asked")).unwrap();
        assert_eq!(asked, "result L7\n");
        too_old.store(false, Relaxed);
        ask.send(9).unwrap();
        assert_eq!(told.recv_timeout(LONG).unwrap().0, 9, "ork is updated");
    }
}
