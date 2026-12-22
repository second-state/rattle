# SPDX-License-Identifier: Apache-2.0

# Lists the calls of a BUILD.bazel. Each gives a line `RULE NAME`, and then a line that starts with a tab for
# each attribute, `ATTRIBUTE VALUE..`, with tabs between the words. What isn't a word, a number, a list or a
# dict of those, or a name that the file gives to one, is `?`. A dict starts with a word `{`, and a `select` is
# what it has for the default.

function next_token() {
    sub(/^([ \t\n]+|#[^\n]*)+/, "", text)
    if (text == "") {
        token = kind = ""
        return
    }
    if (match(text, /^"([^"\\]|\\.)*"/)) kind = "word"
    else if (match(text, /^[A-Za-z_][A-Za-z_0-9.]*/)) kind = "name"
    else if (match(text, /^-?[0-9]+/)) kind = "number"
    else { kind = "mark"; RLENGTH = 1 }
    token = substr(text, 1, RLENGTH)
    text = substr(text, RLENGTH + 1)
    if (kind == "word") {
        token = substr(token, 2, length(token) - 2)
        gsub(/\\"/, "\"", token)
    }
}

# Reads a word, a name, or all that is between two brackets.
function part(    depth, words) {
    depth = 0
    words = ""
    is_list = 0
    do {
        if (kind == "mark") {
            if (token ~ /[[({]/) {
                depth++
                is_list = 1
                if (token == "{") words = words "\t{"
            } else if (token ~ /[])}]/) depth--
            else if (token !~ /[,:]/) words = words "\t?"
        } else if (kind == "name" && token == "select") {
            words = words chosen()
            is_list = 1
            continue
        } else if (kind == "name" && token in constants) {
            words = words constants[token]
            is_list = 1
        } else if (kind == "name" && token !~ /^(True|False|None|PANICKED|OVERFLOWED)$/) {
            words = words "\t?"
        } else {
            words = words "\t" token
        }
        next_token()
    } while (depth > 0 && kind != "")
    return words
}

# Reads a `select`. Its dict has a value for each condition.
function chosen(    condition, words, found) {
    found = "\t?"
    next_token()
    next_token()
    next_token()
    while (kind == "word") {
        condition = token
        next_token()
        next_token()
        words = value()
        if (condition == "//conditions:default") found = words
        if (token == ",") next_token()
    }
    next_token()
    next_token()
    return found
}

function value(    words) {
    words = part()
    while (is_list && kind == "mark" && token == "+") {
        next_token()
        words = words part()
    }
    return words
}

# Skips to a comma or to the end of the call. It gives whether there was anything.
function skip(    depth, count) {
    depth = count = 0
    while (kind != "" && !(depth == 0 && kind == "mark" && token ~ /[,)]/)) {
        if (kind == "mark" && token ~ /[[({]/) depth++
        if (kind == "mark" && token ~ /[])}]/) depth--
        count++
        next_token()
    }
    return count > 0
}

{ text = text $0 "\n" }

END {
    next_token()
    while (kind != "") {
        rule = token
        is_name = kind == "name"
        next_token()
        if (is_name && kind == "mark" && token == "=") {
            next_token()
            words = value()
            if (is_list) constants[rule] = words
            continue
        }
        if (!is_name || token != "(") continue

        next_token()
        name = "?"
        lines = ""
        while (kind != "" && token != ")") {
            if (token == ",") {
                next_token()
                continue
            }
            # An argument without a name may start with a bracket, which `skip` has to count.
            if (kind != "name") {
                skip()
                continue
            }
            attribute = token
            next_token()
            if (token != "=") {
                skip()
                continue
            }
            next_token()
            words = value()
            if (skip()) words = "\t?"
            if (attribute == "name") name = substr(words, 2)
            else lines = lines "\t" attribute words "\n"
        }
        printf "%s\t%s\n%s", rule, name, lines
        next_token()
    }
}
