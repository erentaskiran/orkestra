//! The changed lines of one edit, as the feed gives them.

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Side {
    Same,
    Old,
    New,
}

#[derive(PartialEq, Eq, Debug)]
pub struct Hunk<'a> {
    /// Number of the first line, counted with the hunks above it done.
    pub first: u32,
    /// The whole file is new.
    pub whole: bool,
    pub rows: Vec<(Side, &'a str)>,
}

/// `cut` says that the feed left out the end, so the last line can be a half one.
pub fn hunks(diff: &str, cut: bool) -> Vec<Hunk<'_>> {
    let mut lines: Vec<&str> = diff.split('\n').collect();
    if cut {
        lines.pop();
    }
    let mut found: Vec<Hunk> = Vec::new();
    for line in lines {
        if let Some(place) = line.strip_prefix("@@ ") {
            let mut numbers = place.split(' ').map(|n| n.parse().unwrap_or(0));
            let old: u32 = numbers.next().unwrap_or(0);
            found.push(Hunk {
                first: numbers.next().unwrap_or(old).max(1),
                whole: old == 0,
                rows: Vec::new(),
            });
            continue;
        }
        let Some(hunk) = found.last_mut() else {
            continue;
        };
        let side = match line.as_bytes().first() {
            Some(b' ') => Side::Same,
            Some(b'-') => Side::Old,
            Some(b'+') => Side::New,
            _ => continue,
        };
        hunk.rows.push((side, &line[1..]));
    }
    found
}

/// One file of a change as git writes it. Its rows have the number that they have in the new file, or
/// in the old one when they are lost.
#[derive(PartialEq, Eq, Debug, Default)]
pub struct Changed<'a> {
    pub path: String,
    pub rows: Vec<(Side, u32, &'a str)>,
}

pub fn patch(text: &str) -> Vec<Changed<'_>> {
    let mut files: Vec<Changed> = Vec::new();
    // The numbers of the next old and new line, and how many of each are still to come.
    let (mut old, mut new) = ((0, 0), (0, 0));
    for line in text.split('\n') {
        if let Some(names) = line.strip_prefix("diff --git ") {
            let name = names.rsplit_once(" b/").or(names.rsplit_once(" \"b/"));
            files.push(Changed {
                path: plain(name.map_or(names, |n| n.1)),
                rows: Vec::new(),
            });
            (old.1, new.1) = (0, 0);
            continue;
        }
        let Some(file) = files.last_mut() else {
            continue;
        };
        if old.1 + new.1 == 0 {
            if let Some(range) = line.strip_prefix("@@ -") {
                let mut ranges = range.split(' ').map(extent);
                old = ranges.next().unwrap_or_default();
                new = ranges.next().unwrap_or_default();
            }
            continue;
        }
        let side = match line.as_bytes().first() {
            Some(b'-') => Side::Old,
            Some(b'+') => Side::New,
            Some(b'\\') => continue,
            _ => Side::Same,
        };
        let number = if side == Side::Old { old.0 } else { new.0 };
        file.rows
            .push((side, number, line.get(1..).unwrap_or_default()));
        for at in match side {
            Side::Old => [Some(&mut old), None],
            Side::New => [Some(&mut new), None],
            Side::Same => [Some(&mut old), Some(&mut new)],
        }
        .into_iter()
        .flatten()
        {
            *at = (at.0 + 1, at.1.saturating_sub(1));
        }
    }
    files
}

/// `12,3` and `+12,3` begin at line 12 and have three lines, `12` has one.
fn extent(range: &str) -> (u32, u32) {
    let range = range.trim_start_matches('+');
    let (first, many) = range.split_once(',').unwrap_or((range, "1"));
    (first.parse().unwrap_or(0), many.parse().unwrap_or(0))
}

/// git puts a name with odd letters into quotes and writes these as numbers of bytes.
fn plain(name: &str) -> String {
    let Some(name) = name.strip_suffix('"') else {
        return name.into();
    };
    let mut bytes = Vec::new();
    let mut rest = name.bytes();
    while let Some(byte) = rest.next() {
        let next = match byte {
            b'\\' => rest.next(),
            byte => {
                bytes.push(byte);
                continue;
            }
        };
        bytes.push(match next {
            Some(b't') => b'\t',
            Some(b'n') => b'\n',
            Some(first @ b'0'..=b'3') => {
                let digits = [Some(first), rest.next(), rest.next()];
                let digits = digits.into_iter().flatten().map(|d| d.wrapping_sub(b'0'));
                digits.fold(0, |sum: u8, d| sum.wrapping_mul(8).wrapping_add(d))
            }
            Some(other) => other,
            None => break,
        });
    }
    String::from_utf8_lossy(&bytes).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_patch_of_git_comes_apart() {
        let text = "diff --git a/a b.py b/a b.py\nindex 1..2 100644\n--- a/a b.py\n+++ b/a b.py\n\
            @@ -3,2 +3,2 @@ def x():\n same\n--- old\n+++ new\n@@ -9 +9,0 @@\n-gone\n\
            \\ No newline at end of file\n\
            diff --git a/w.png b/w.png\nBinary files a/w.png and b/w.png differ\n\
            diff --git \"a/\\303\\274.py\" \"b/\\303\\274.py\"\nnew file mode 100644\n--- /dev/null\n\
            +++ \"b/\\303\\274.py\"\n@@ -0,0 +1 @@\n+one\n";
        let files = patch(text);
        let paths: Vec<&str> = files.iter().map(|f| &*f.path).collect();
        assert_eq!(paths, ["a b.py", "w.png", "\u{fc}.py"]);
        let rows = [
            (Side::Same, 3, "same"),
            (Side::Old, 4, "-- old"),
            (Side::New, 4, "++ new"),
            (Side::Old, 9, "gone"),
        ];
        assert_eq!(files[0].rows, rows);
        assert!(files[1].rows.is_empty());
        assert_eq!(files[2].rows, [(Side::New, 1, "one")]);
        assert!(patch("").is_empty());
    }

    #[test]
    fn hunks_have_their_place_and_sides() {
        let found = hunks("@@ 3 3\n a\n-b\n+c\n@@ 9 9\n+@@ d", false);
        assert_eq!(found.len(), 2);
        assert_eq!((found[0].first, found[0].whole), (3, false));
        let rows = [(Side::Same, "a"), (Side::Old, "b"), (Side::New, "c")];
        assert_eq!(found[0].rows, rows);
        assert_eq!(found[1].rows, [(Side::New, "@@ d")]);
    }

    #[test]
    fn a_cut_diff_loses_its_half_line() {
        assert_eq!(hunks("@@ 0 1\n+whole\n+ha", true)[0].rows.len(), 1);
    }

    #[test]
    fn a_note_about_the_file_end_is_no_line() {
        let found = hunks("@@ 1 1\n-a\n\\ No newline at end of file\n+b", false);
        assert_eq!(found[0].rows.len(), 2);
    }
}
