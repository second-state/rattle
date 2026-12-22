// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! A text user interface, to compile to WebAssembly and run in WasmEdge in a terminal:
//!
//! ```sh
//! wasmedge tui.wasm
//! ```
//!
//! It is a list of tasks. The screen is drawn with ANSI escape sequences, which any terminal
//! understands, on the standard output. WASI preview 1 has no way to put the terminal in raw mode,
//! so a command is a line: the keys come when Enter is pressed.

use std::io::{self, BufRead, Write};
use std::thread::sleep;
use std::time::Duration;

const WIDTH: usize = 56;
const RESET: &str = "\x1b[0m";
const BOLD: &str = "\x1b[1m";
const DIM: &str = "\x1b[2m";
const GREEN: &str = "\x1b[32m";
const YELLOW: &str = "\x1b[33m";
const CYAN: &str = "\x1b[36m";
const RED: &str = "\x1b[31m";

struct Task {
    title: String,
    is_done: bool,
}

struct App {
    tasks: Vec<Task>,
    message: String,
}

/// A line of the box, padded to its width. `shown` is how many columns `text` takes, since the
/// escape sequences in it take none.
fn row(out: &mut String, text: &str, shown: usize) {
    out.push_str(CYAN);
    out.push_str("│ ");
    out.push_str(RESET);
    out.push_str(text);
    for _ in shown..WIDTH - 4 {
        out.push(' ');
    }
    out.push_str(CYAN);
    out.push_str(" │");
    out.push_str(RESET);
    out.push('\n');
}

fn rule(out: &mut String, left: char, right: char) {
    out.push_str(CYAN);
    out.push(left);
    for _ in 0..WIDTH - 2 {
        out.push('─');
    }
    out.push(right);
    out.push_str(RESET);
    out.push('\n');
}

impl App {
    fn draw(&self) -> String {
        // Clears the screen, and moves to its first corner.
        let mut out = String::from("\x1b[2J\x1b[H");
        rule(&mut out, '┌', '┐');
        let title = "Tasks, in Rattle on WebAssembly";
        row(&mut out, &format!("{BOLD}{title}{RESET}"), title.len());
        rule(&mut out, '├', '┤');
        if self.tasks.is_empty() {
            let text = "nothing to do";
            row(&mut out, &format!("{DIM}{text}{RESET}"), text.len());
        }
        for (index, task) in self.tasks.iter().enumerate() {
            let (mark, color) = if task.is_done { ("✔", GREEN) } else { ("·", YELLOW) };
            let mut title = task.title.clone();
            if title.chars().count() > WIDTH - 12 {
                title = title.chars().take(WIDTH - 13).collect();
                title.push('…');
            }
            let shown = format!("{:>2} {mark} {title}", index + 1).chars().count();
            row(&mut out, &format!("{DIM}{:>2}{RESET} {color}{mark}{RESET} {title}", index + 1), shown);
        }
        rule(&mut out, '├', '┤');
        let done = self.tasks.iter().filter(|it| it.is_done).count();
        let total = self.tasks.len();
        let cells = WIDTH - 20;
        let filled = if total == 0 { 0 } else { cells * done / total };
        let mut bar = String::new();
        for cell in 0..cells {
            bar.push(if cell < filled { '█' } else { '░' });
        }
        let count = format!(" {done}/{total} done");
        row(&mut out, &format!("{GREEN}{bar}{RESET}{count}"), cells + count.len());
        rule(&mut out, '└', '┘');
        out.push_str(&format!("{DIM}add TEXT · done N · undo N · remove N · clear · quit{RESET}\n"));
        if !self.message.is_empty() {
            out.push_str(&format!("{RED}{}{RESET}\n", self.message));
        }
        out.push_str(&format!("{BOLD}>{RESET} "));
        out
    }

    /// Runs a command, and gives whether to go on.
    fn run(&mut self, line: &str) -> bool {
        self.message.clear();
        let (command, rest) = line.trim().split_once(' ').unwrap_or((line.trim(), ""));
        let number = rest.trim().parse::<usize>().ok().filter(|it| *it >= 1 && *it <= self.tasks.len());
        match (command, number) {
            ("quit", _) | ("q", _) => return false,
            ("", _) => {}
            ("add", _) if !rest.trim().is_empty() => self.tasks.push(Task { title: String::from(rest.trim()), is_done: false }),
            ("done", Some(number)) => self.tasks[number - 1].is_done = true,
            ("undo", Some(number)) => self.tasks[number - 1].is_done = false,
            ("remove", Some(number)) => {
                self.tasks.remove(number - 1);
            }
            ("clear", _) => self.tasks.retain(|it| !it.is_done),
            ("add", _) => self.message = String::from("add needs a text"),
            ("done", None) | ("undo", None) | ("remove", None) => self.message = format!("{command} needs a task's number"),
            _ => self.message = format!("`{command}` is no command"),
        }
        true
    }
}

/// A bar that fills while the program starts, to show that the screen can be redrawn in place.
fn splash(out: &mut impl Write) -> io::Result<()> {
    for step in 0..=20 {
        let mut bar = String::new();
        for cell in 0..20 {
            bar.push(if cell < step { '█' } else { '░' });
        }
        write!(out, "\r{CYAN}starting{RESET} {GREEN}{bar}{RESET} {:>3}%", step * 5)?;
        out.flush()?;
        sleep(Duration::from_millis(25));
    }
    writeln!(out)
}

fn main() -> io::Result<()> {
    let mut app = App {
        tasks: vec![
            Task { title: String::from("compile Rattle to WebAssembly"), is_done: true },
            Task { title: String::from("run it in WasmEdge"), is_done: true },
            Task { title: String::from("draw a text interface"), is_done: false },
        ],
        message: String::new(),
    };
    let mut out = io::stdout();
    splash(&mut out)?;
    let input = io::stdin();
    loop {
        out.write_all(app.draw().as_bytes())?;
        out.flush()?;
        let mut line = String::new();
        if input.lock().read_line(&mut line)? == 0 || !app.run(&line) {
            break;
        }
    }
    writeln!(out, "\n{DIM}bye{RESET}")
}
