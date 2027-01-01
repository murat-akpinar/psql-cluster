#!/usr/bin/env python3
"""lint-exec-input.py SCRIPT...: finds a "docker exec" with -T or -i that would read the caller's input.

It reads standard input to the end: the answer to a question, or the list that a loop goes through. So the input must be
stated: "<", "<<", a pipe, or "exec < /dev/null" before it. A function may leave that to its callers; then each is checked.
"""
import dataclasses
import pathlib
import re
import sys

# ponytail: a heuristic, not a shell parser. Not seen: a quoted "-i" or function name, trap 'f', backticks, $(...) in the
# body of a heredoc, a heredoc on another fd, whether an exec in an "if" runs, an exec in a function or in {...} that gives
# the input back, a loop in a function that reads what its caller states. If one of these hides a bug, use a real parser.

# The options right after the word exec; what follows belongs to the command in the container. An expansion (Q if it was
# quoted) counts as options only right before another one, otherwise it is the container.
EXEC = re.compile(r"\S\s+exec((?:(?:\s+[Q$]\S*)?\s+-\S+(?:\s+[^-\s]\S*)?)+)")
READS = re.compile(r"\s(?:-[dt]*[iT]\S*|--(?:interactive|no-tty)(?:=true)?)(?=\s|$)")
OWN_INPUT = re.compile(r"\s*exec\s+[\d<>&]")
INPUT_FROM = re.compile(r"(?<!\S)0?<\s*(\S+)")
LOOP = re.compile(r"\s*(?:(?:do|then|else)\s+)*(?:while|until|for)\b")
LOOP_END = re.compile(r"\s*done\b")
FUNCTION = re.compile(r"\s*(?:function\s+)?([\w-]+)\s*\(\)\s*$")
HEREDOC = re.compile(r"<<(-?)[ \t]*(['\"]?)([\w.-]+)\2")
# With one level of brackets inside; "<<" is a shift there.
ARITHMETIC = r"\(\((?:[^()]|\([^()]*\))*\)\)"
# Inside quotes and ${...} only these mean something.
QUOTED = re.compile(rf'\\.|"|\$\{{|\${ARITHMETIC}|\$\(|\}}', re.DOTALL)
# In this order: the longer ones first.
CODE = re.compile(rf"""
    (?P<skip>\\.|'[^']*'|\$?{ARITHMETIC}|[0-9]*[<>]&|&>|>\||\(\)|(?<![^\s;&|(])\#[^\n]*)
  | (?P<here_string><<<) | (?P<heredoc><<) | (?P<open>"|\$\{{|\$\(|[<>]\(|\()
  | (?P<input>(?:(?<![^\s])[0-9]+)?<) | (?P<pipe>\|(?!\|)&?) | (?P<end>\|\||&&?|;+|\n)
  | (?P<group>\{{(?=\s)) | (?P<close>\)|\}})""", re.VERBOSE | re.DOTALL)
CLOSED_BY = {'"': '"', "${": "}", "{": "}"}


@dataclasses.dataclass
class Command:
    line: int
    piped: bool = False
    text: str = ""
    input: bool = False
    safe: bool = False
    function: str | None = None


@dataclasses.dataclass
class Frame:
    closed_by: str
    quoted: bool
    command: Command
    function: str | None = None


class Script:
    """Splits a script into its simple commands. Quoted text and nested commands are left out of a command's text."""

    def __init__(self, text):
        self.text, self.at = text, 0
        self.commands, self.heredocs, self.loops, self.safe = [], [], [], False
        self.frames = [Frame("", False, Command(1))]
        while self.at < len(text):
            self.step()
        self.end()
        if len(self.frames) > 1:
            raise ValueError(f"line {self.frames[-1].command.line}: {self.frames[-1].closed_by} is missing")

    @property
    def frame(self):
        return self.frames[-1]

    def line(self):
        return self.text.count("\n", 0, self.at) + 1

    def step(self):
        frame = self.frame
        found = (QUOTED if frame.quoted else CODE).match(self.text, self.at)
        if not found:
            self.add(self.text[self.at])
            self.at += 1
        elif frame.quoted:
            self.at = found.end()
            self.inside_quotes(found[0])
        else:
            getattr(self, found.lastgroup)(found[0])

    def add(self, text):
        command = self.frame.command
        if not command.text.strip():
            command.line = self.line()
        command.text += text

    def inside_quotes(self, token):
        if token == self.frame.closed_by:
            self.frames.pop()
        elif token in ('"', "${", "$("):
            self.push(token)

    def push(self, token, function=None):
        self.frames.append(Frame(CLOSED_BY.get(token, ")"), token in ('"', "${"), Command(self.line()), function))

    def skip(self, token):
        # A word stays a word, but what it says is not code.
        said = token[0] in "\\'$" or token.startswith("((")
        word = "" if token.startswith("#") else " " if token == "\\\n" else "Q" if said else token
        if word:
            self.add(word)
        self.at += len(token)

    def open(self, token):
        function = self.named() if token == "(" else None
        self.add("Q")
        self.at += len(token)
        self.push(token, function)

    def group(self, token):
        function = self.named()
        self.add("{")
        self.at += len(token)
        self.push(token, function)

    def named(self):
        found = FUNCTION.match(self.frame.command.text)
        return found[1] if found else None

    def close(self, token):
        if token == "}" and (self.frame.closed_by != "}" or self.frame.command.text.strip()):
            self.add(token)
            self.at += 1
            return
        # Without an open one, ")" ends the pattern of a case.
        self.end()
        self.at += 1
        if self.frame.closed_by == token:
            self.frames.pop()

    def here_string(self, token):
        self.frame.command.input = True
        self.at += len(token)

    def heredoc(self, _):
        found = HEREDOC.match(self.text, self.at)
        if not found:
            raise ValueError(f"line {self.line()}: a heredoc without a name")
        self.heredocs.append((self.line(), found[1], found[3]))
        self.frame.command.input = True
        self.at = found.end()

    def input(self, token):
        if token in ("<", "0<"):
            self.frame.command.input = True
        self.add(token)
        self.at += len(token)

    def pipe(self, token):
        self.end(piped=True)
        self.at += len(token)

    def end(self, token="", piped=False):
        command = self.frame.command
        self.at += len(token)
        if token == "\n":
            self.skip_heredocs()
            if not command.text.strip():
                return  # "|" may end a line: the next command is still the one behind it
        command.function = next((f.function for f in reversed(self.frames) if f.function), None)
        command.safe = self.safe
        self.commands.append(command)
        self.loop(command)
        sources = INPUT_FROM.findall(command.text)
        if sources and len(self.frames) == 1 and OWN_INPUT.match(command.text):
            self.safe = sources[-1] == "/dev/null"
        self.frame.command = Command(self.line(), piped)

    def loop(self, command):
        """A loop with an input of its own, such as a list of nodes, is not safe inside."""
        if LOOP.match(command.text):
            self.loops.append(len(self.commands) - 1)
        elif LOOP_END.match(command.text) and self.loops:
            inside = self.commands[self.loops.pop():]
            if command.input or inside[0].piped:
                for one in inside:
                    one.safe = False

    def skip_heredocs(self):
        for line, tabs, name in self.heredocs:
            indent = r"\t*" if tabs else ""
            last = re.compile(rf"^{indent}{re.escape(name)}$\n?", re.MULTILINE).search(self.text, self.at)
            if not last:
                raise ValueError(f"line {line}: the heredoc {name} has no end")
            self.at = last.end()
        self.heredocs = []


def reads_input(command):
    return any(READS.search(options[1]) for options in EXEC.finditer(command.text))


def open_calls(commands):
    """Line and reason of each call without an input of its own."""
    # Inside a function it is the place of the call that decides, so "safe" counts there only if nothing calls it.
    calls = [c for c in commands if not (c.piped or c.input or (c.safe and not c.function))]
    # Each with the functions and lines it was reached through.
    found = [(c, (), ()) for c in calls if reads_input(c)]
    problems = []
    while found:
        command, functions, lines = found.pop()
        name = command.function
        users = [c for c in commands if name and name in re.split(r"[\s<>&]+", c.text) and c.function != name]
        if not users and not command.safe:
            behind = f" (through line {', '.join(map(str, lines))})" if lines else ""
            problems.append((command.line, f"docker exec reads the caller's input; state it, for example < /dev/null{behind}"))
        elif name not in functions:
            found += [(c, (*functions, name), (*lines, command.line)) for c in users if c in calls]
    return sorted(set(problems))


def check(path):
    try:
        return [f"{path}:{line}: {text}" for line, text in open_calls(Script(pathlib.Path(path).read_text()).commands)]
    except ValueError as error:
        return [f"{path}: cannot be checked: {error}"]


if __name__ == "__main__":
    if not sys.argv[1:]:
        sys.exit(__doc__)
    sys.exit("\n".join(problem for path in sys.argv[1:] for problem in check(path)) or None)
