// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Writing JSON. Each function gives a text that is a JSON value, to pass to another of them or to
//! `Response::json`.

/// A string, with its quotes.
pub fn string(text: &str) -> String {
    let mut written = String::from("\"");
    for character in text.chars() {
        match character {
            '"' => written.push_str("\\\""),
            '\\' => written.push_str("\\\\"),
            '\n' => written.push_str("\\n"),
            '\r' => written.push_str("\\r"),
            '\t' => written.push_str("\\t"),
            it if (it as u32) < 0x20 => written.push_str(&format!("\\u{:04x}", it as u32)),
            it => written.push(it),
        }
    }
    written.push('"');
    written
}

/// An object of those names, whose values are JSON already.
pub fn object(fields: &[(&str, String)]) -> String {
    let mut written = String::from("{");
    for (index, (name, value)) in fields.iter().enumerate() {
        if index > 0 {
            written.push(',');
        }
        written.push_str(&string(name));
        written.push(':');
        written.push_str(value);
    }
    written.push('}');
    written
}

/// An array of values that are JSON already.
pub fn array(items: &[String]) -> String {
    format!("[{}]", items.join(","))
}
