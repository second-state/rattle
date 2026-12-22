// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Text tools on the standard input, to compile to WebAssembly and run in WasmEdge:
//!
//! ```sh
//! echo "Hello, wide World" | wasmedge text.wasm upper
//! echo "Hello, wide World" | wasmedge text.wasm reverse
//! echo "A man, a plan, a canal: Panama" | wasmedge text.wasm palindrome
//! wasmedge text.wasm words < README.md
//! echo "secret" | wasmedge text.wasm rot13
//! ```

use std::collections::BTreeMap;
use std::env;
use std::io::{self, Read};

fn reversed(line: &str) -> String {
    line.chars().rev().collect()
}

fn rot13(text: &str) -> String {
    text.chars()
        .map(|letter| match letter {
            'a'..='z' => (((letter as u8 - b'a') + 13) % 26 + b'a') as char,
            'A'..='Z' => (((letter as u8 - b'A') + 13) % 26 + b'A') as char,
            other => other,
        })
        .collect()
}

fn is_palindrome(line: &str) -> bool {
    let letters: Vec<char> = line.chars().filter(|it| it.is_alphanumeric()).map(|it| it.to_ascii_lowercase()).collect();
    let count = letters.len();
    (0..count / 2).all(|index| letters[index] == letters[count - 1 - index])
}

/// Each word with how often it comes, the most frequent first.
fn word_counts(text: &str) -> Vec<(String, usize)> {
    let mut counts: BTreeMap<String, usize> = BTreeMap::new();
    for word in text.split(|it: char| !it.is_alphanumeric()) {
        if !word.is_empty() {
            *counts.entry(word.to_lowercase()).or_insert(0) += 1;
        }
    }
    let mut list: Vec<(String, usize)> = counts.into_iter().collect();
    list.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    list
}

fn title_case(line: &str) -> String {
    let mut out = String::new();
    let mut starts_word = true;
    for letter in line.chars() {
        if starts_word {
            out.extend(letter.to_uppercase());
        } else {
            out.extend(letter.to_lowercase());
        }
        starts_word = !letter.is_alphanumeric();
    }
    out
}

fn main() -> u8 {
    let command = env::args().nth(1).unwrap_or_default();
    let mut text = String::new();
    if let Err(error) = io::stdin().read_to_string(&mut text) {
        eprintln!("the input can't be read: {error}");
        return 1;
    }
    match command.as_str() {
        "upper" => print!("{}", text.to_uppercase()),
        "lower" => print!("{}", text.to_lowercase()),
        "title" => {
            for line in text.lines() {
                println!("{}", title_case(line));
            }
        }
        "reverse" => {
            for line in text.lines() {
                println!("{}", reversed(line));
            }
        }
        "rot13" => print!("{}", rot13(&text)),
        "palindrome" => {
            for line in text.lines() {
                println!("{}: {}", if is_palindrome(line) { "yes" } else { "no" }, line);
            }
        }
        "count" => {
            println!("{} lines, {} words, {} characters, {} bytes", text.lines().count(), text.split_whitespace().count(), text.chars().count(), text.len());
        }
        "words" => {
            for (word, count) in word_counts(&text).iter().take(10) {
                println!("{count:>5} {word}");
            }
        }
        _ => {
            eprintln!("usage: text upper|lower|title|reverse|rot13|palindrome|count|words < INPUT");
            return 2;
        }
    }
    0
}
