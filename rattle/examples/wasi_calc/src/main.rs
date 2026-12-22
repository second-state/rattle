// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! A command-line calculator, to compile to WebAssembly and run in WasmEdge:
//!
//! ```sh
//! wasmedge calc.wasm eval "2 * (3 + 4) ^ 2 - 10 / 4"
//! wasmedge calc.wasm fib 150
//! wasmedge calc.wasm primes 60
//! wasmedge calc.wasm stats 3 1 4 1 5 9 2 6
//! ```

use std::env;

/// A parser of `+ - * / ^`, parentheses and numbers, by precedence.
struct Parser<'a> {
    text: &'a [u8],
    at: usize,
}

impl<'a> Parser<'a> {
    fn peek(&mut self) -> Option<u8> {
        while self.at < self.text.len() && self.text[self.at] == b' ' {
            self.at += 1;
        }
        self.text.get(self.at).copied()
    }

    fn sum(&mut self) -> Result<f64, String> {
        let mut value = self.product()?;
        loop {
            match self.peek() {
                Some(b'+') => {
                    self.at += 1;
                    value += self.product()?;
                }
                Some(b'-') => {
                    self.at += 1;
                    value -= self.product()?;
                }
                _ => return Ok(value),
            }
        }
    }

    fn product(&mut self) -> Result<f64, String> {
        let mut value = self.power()?;
        loop {
            match self.peek() {
                Some(b'*') => {
                    self.at += 1;
                    value *= self.power()?;
                }
                Some(b'/') => {
                    self.at += 1;
                    let divisor = self.power()?;
                    if divisor == 0.0 {
                        return Err(String::from("division by zero"));
                    }
                    value /= divisor;
                }
                _ => return Ok(value),
            }
        }
    }

    fn power(&mut self) -> Result<f64, String> {
        let base = self.atom()?;
        if self.peek() == Some(b'^') {
            self.at += 1;
            let exponent = self.power()?;
            return Ok(base.powf(exponent));
        }
        Ok(base)
    }

    fn atom(&mut self) -> Result<f64, String> {
        match self.peek() {
            Some(b'(') => {
                self.at += 1;
                let value = self.sum()?;
                if self.peek() != Some(b')') {
                    return Err(format!("a `)` is missing at {}", self.at));
                }
                self.at += 1;
                Ok(value)
            }
            Some(b'-') => {
                self.at += 1;
                Ok(-self.atom()?)
            }
            Some(byte) if byte.is_ascii_digit() || byte == b'.' => {
                let start = self.at;
                while self.at < self.text.len() && (self.text[self.at].is_ascii_digit() || self.text[self.at] == b'.') {
                    self.at += 1;
                }
                let word = core::str::from_utf8(&self.text[start..self.at]).unwrap_or("");
                word.parse::<f64>().map_err(|_| format!("`{word}` is no number"))
            }
            Some(byte) => Err(format!("`{}` at {} isn't expected", byte as char, self.at)),
            None => Err(String::from("the expression ends early")),
        }
    }
}

fn evaluate(text: &str) -> Result<f64, String> {
    let mut parser = Parser { text: text.as_bytes(), at: 0 };
    let value = parser.sum()?;
    match parser.peek() {
        None => Ok(value),
        Some(byte) => Err(format!("`{}` at {} isn't expected", byte as char, parser.at)),
    }
}

/// The Fibonacci number at an index. A `u128` holds them up to index 186.
fn fibonacci(index: u32) -> Option<u128> {
    let (mut before, mut last) = (0u128, 1u128);
    for _ in 0..index {
        let next = before.checked_add(last)?;
        before = last;
        last = next;
    }
    Some(before)
}

/// The primes below a bound, by a sieve.
fn primes_below(bound: usize) -> Vec<usize> {
    let mut is_composite = vec![false; bound.max(2)];
    let mut primes = Vec::new();
    for number in 2..bound {
        if is_composite[number] {
            continue;
        }
        primes.push(number);
        let mut multiple = number * number;
        while multiple < bound {
            is_composite[multiple] = true;
            multiple += number;
        }
    }
    primes
}

fn statistics(numbers: &[f64]) -> (f64, f64, f64, f64) {
    let count = numbers.len() as f64;
    let mean = numbers.iter().sum::<f64>() / count;
    let variance = numbers.iter().map(|it| (it - mean) * (it - mean)).sum::<f64>() / count;
    let least = numbers.iter().fold(f64::INFINITY, |a, b| a.min(*b));
    let most = numbers.iter().fold(f64::NEG_INFINITY, |a, b| a.max(*b));
    (mean, variance.sqrt(), least, most)
}

fn run(words: &[String]) -> Result<(), String> {
    let usage = "usage: calc eval EXPRESSION | fib INDEX | primes BOUND | stats NUMBER...";
    let Some(command) = words.first() else {
        return Err(String::from(usage));
    };
    let rest = &words[1..];
    match command.as_str() {
        "eval" => {
            let text = rest.join(" ");
            println!("{} = {}", text.trim(), evaluate(&text)?);
        }
        "fib" => {
            let index: u32 = rest.first().and_then(|it| it.parse().ok()).ok_or("fib needs an index")?;
            match fibonacci(index) {
                Some(number) => println!("fib({index}) = {number}"),
                None => return Err(format!("fib({index}) doesn't fit in 128 bits")),
            }
        }
        "primes" => {
            let bound: usize = rest.first().and_then(|it| it.parse().ok()).ok_or("primes needs a bound")?;
            let primes = primes_below(bound);
            let shown: Vec<String> = primes.iter().map(|it| it.to_string()).collect();
            println!("{} primes below {bound}: {}", primes.len(), shown.join(" "));
        }
        "stats" => {
            let mut numbers = Vec::new();
            for word in rest {
                numbers.push(word.parse::<f64>().map_err(|_| format!("`{word}` is no number"))?);
            }
            if numbers.is_empty() {
                return Err(String::from("stats needs numbers"));
            }
            let (mean, deviation, least, most) = statistics(&numbers);
            println!("count {}  mean {mean:.4}  deviation {deviation:.4}  least {least}  most {most}", numbers.len());
        }
        _ => return Err(String::from(usage)),
    }
    Ok(())
}

fn main() -> u8 {
    let words: Vec<String> = env::args().skip(1).collect();
    match run(&words) {
        Ok(()) => 0,
        Err(message) => {
            eprintln!("{message}");
            2
        }
    }
}
