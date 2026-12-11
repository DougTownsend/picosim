"""
Assembler and linker messages turned into something a beginner can act on.

explain() takes the raw text that arm-none-eabi-gcc printed and the .s file,
and returns one entry per problem: the line number, that line of the file,
the message without temporary paths, and a hint saying what usually causes
it.  The hints match the guide's Troubleshooting page.
"""

import re

# (pattern in the message, hint)
HINTS = [
    (r"cannot honor width suffix",
     "A missing S (write adds, not add; movs, not mov with a #constant), or a register "
     "from R8 to R12. Most instructions only take R0-R7."),
    (r"invalid immediate: .* is out of range",
     "The constant is too big or negative: movs and cmp take 0 to 255. For a bigger number, "
     "use ldr r0, =value."),
    (r"immediate value out of range",
     "adds / subs with one register (adds r0, #200) take 0 to 255, but with two registers "
     "(adds r0, r1, #5) only 0 to 7. Use the one-register form, or put the constant in a "
     "register first."),
    (r"invalid immediate for stack address calculation",
     "add sp, #n and sub sp, #n take a multiple of 4 from 0 to 508."),
    (r"invalid offset, value too big",
     "A load or store offset that is too big, negative or not a multiple of the size; or, on an "
     "ldr rX, =value line, a literal pool too far away (put .ltorg after a b or pop)."),
    (r"bad arguments to instruction|syntax error|garbage following instruction",
     "Check the commas and the # before constants (movs r0, #1), and the register names."),
    (r"bad instruction",
     "Not an instruction the assembler knows: check the spelling. Labels need a colon (loop:)."),
    (r"undefined reference to",
     "A branch, bl or ldr =label names a label that does not exist. Check its spelling "
     "(capitals matter) and that the label's line ends with a colon."),
    (r"symbol .* is already defined",
     "The same label is used twice. Give each label its own name."),
    (r"branch out of range",
     "The branch target is too far away for this branch. Use b to a label nearer, or bl."),
    (r"selected processor does not support",
     "Not a Cortex-M0+ instruction (it exists on bigger ARM chips). The Instructions page "
     "lists what the M0+ has."),
    (r"lo register required",
     "This instruction only takes R0-R7."),
]

# A character constant with more than one character in it: #'Hello'
_MULTI_CHAR = re.compile(r"#\s*'([^'\\]{2,})'")
MULTI_CHAR_HINT = ("A character in quotes is one character: #'H' is the number 72, the code for H. "
                   "A register holds one character at a time, so put each letter in R0 and print it "
                   "before the next (movs r0, #'H' then bl putchar).")
TOOL_HINT = ("Install the ARM toolchain as installation.md says (or ask your teacher). Then check it "
             "in a terminal: picosim --run examples/01_hello.s should print Hi!")

_LINE = re.compile(r"^(?P<file>[^:\n]+\.s):(?P<line>\d+): (?:Error|Warning): (?P<msg>.*)$")
# the C compiler's form (a .c file in the C view): file:line:column: error: ...
_C_LINE = re.compile(r"^(?P<file>[^:\n]+\.c):(?P<line>\d+):\d+: (?:fatal )?(?:error|warning): (?P<msg>.*)$")
_UNDEF = re.compile(r"undefined reference to [`'](?P<name>[^'`]+)'")
_NOISE = re.compile(r"Assembler messages:|cannot find entry symbol|collect2: error|"
                    r"ld returned \d+ exit status|in function `")


def hint_for(msg, source=""):
    """The hint for an assembler message; `source` (the line it is about)
    makes it more exact where the message alone is not enough."""
    code = source.split("@")[0]
    m = _MULTI_CHAR.search(code)
    if m and re.search(r"garbage following instruction|bad expression|syntax error|bad arguments", msg):
        return MULTI_CHAR_HINT
    if re.search(r"immediate value out of range", msg) and re.match(r"\s*(adds|subs)\b", code, re.I):
        regs = re.findall(r"\b(?:r\d+|sp|lr|pc)\b", code.split(None, 1)[1] if len(code.split(None, 1)) > 1 else "", re.I)
        if len(regs) >= 2 and regs[0].lower() != regs[1].lower():     # adds r0, r0, #n is the one-register form
            return ("With two registers (adds r0, r1, #5), adds and subs take only 0 to 7. "
                    "Use the one-register form (adds r0, #200 takes 0 to 255), or put the constant "
                    "in a register first.")
        return ("adds and subs on one register (adds r0, #200) take 0 to 255. For a bigger number, "
                "put it in a register first (ldr r1, =value) and add the registers.")
    for pat, hint in HINTS:
        if re.search(pat, msg):
            return hint
    return ""


def explain(raw, s_path):
    """[{line, source, message, hint}] for the problems in `raw` (line 0 when
    the message names no line).  Empty if nothing could be recognised."""
    try:
        with open(s_path, encoding="utf-8", errors="replace") as f:
            src = f.read().split("\n")
    except OSError:
        src = []

    def text(n):
        return src[n - 1].strip() if 0 < n <= len(src) else ""

    out = []
    seen = set()
    if re.search(r"arm-none-eabi-gcc not found", raw):
        return [{"line": 0, "source": "", "message": "the ARM assembler (arm-none-eabi-gcc) was not found on this computer",
                 "hint": TOOL_HINT}]
    for row in raw.splitlines():
        row = row.strip()
        m = _LINE.match(row)
        if m:
            n = int(m.group("line"))
            msg = m.group("msg").strip()
            if (n, msg) not in seen:
                seen.add((n, msg))
                out.append({"line": n, "source": text(n), "message": msg, "hint": hint_for(msg, text(n))})
            continue
        m = _C_LINE.match(row)
        if m:
            n = int(m.group("line"))
            msg = m.group("msg").strip()
            if (n, msg) not in seen:
                seen.add((n, msg))
                out.append({"line": n, "source": text(n), "message": msg, "hint": ""})
            continue
        u = _UNDEF.search(row)
        if u:
            name = u.group("name")
            # the linker gives no line: find the first line that uses the name
            n = next((i + 1 for i, l in enumerate(src)
                      if re.search(r"(^|[\s,=])" + re.escape(name) + r"\b", l.split("@")[0])
                      and not l.strip().startswith(name + ":")), 0)
            key = ("undef", name)
            if key not in seen:
                seen.add(key)
                out.append({"line": n, "source": text(n),
                            "message": f"there is no label called {name}", "hint": hint_for("undefined reference to")})
    out.sort(key=lambda e: (e["line"] == 0, e["line"]))
    return out


def clean(raw):
    """The raw message without temporary paths and linker noise (for the
    rare message explain() does not recognise)."""
    keep = []
    for row in raw.splitlines():
        if not row.strip() or _NOISE.search(row) or row.startswith("Assembler/linker error"):
            continue
        keep.append(re.sub(r"(/[^\s:]+/)+([^/\s:]+)", r"\2", row))
    return "\n".join(keep)
