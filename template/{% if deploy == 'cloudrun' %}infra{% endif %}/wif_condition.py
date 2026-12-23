"""Merge this repo's clause into a Workload Identity provider's attribute condition.

infra/setup.sh calls this when the GitHub provider already exists. A provider can be shared with other repos (its
condition is then one `||` of per-repo clauses), so setup.sh replaces only this repo's clause and keeps every other
repo's clause word for word. It refuses (exit 1, nothing changed) when it can't tell whose a clause is: every kept
clause must pin `assertion.repository` to one other repo as a top-level `&&` term, so it can never admit a token
from this repo, and the provider still admits only this repo's deploy.yml runs on main.

    python3 -I wif_condition.py <repo> <our clause> <current condition>

prints the condition to set. Notes on what it kept go to stderr. Standard library only.
"""

import re
import sys

PIN = re.compile(r"""^assertion\.repository\s*==\s*(?:'([^'\\]*)'|"([^"\\]*)")$""")


class ConditionError(ValueError):
    pass


def _scan(expr: str):
    """Yield (index, char, depth) for each char outside a string literal; raise on unbalanced input."""
    depth, quote, i = 0, "", 0
    while i < len(expr):
        c = expr[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        else:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth < 0:
                    raise ConditionError("unbalanced parentheses")
            yield i, c, depth
        i += 1
    if quote:
        raise ConditionError("unterminated string")
    if depth:
        raise ConditionError("unbalanced parentheses")


def split_top(expr: str, op: str) -> list[str]:
    """Split on `op` (`||` or `&&`) outside parentheses and strings."""
    parts, start, skip = [], 0, -1
    for i, _c, depth in _scan(expr):
        if i <= skip:
            continue
        if depth == 0 and expr.startswith(op, i):
            parts.append(expr[start:i].strip())
            start, skip = i + len(op), i + len(op) - 1
    parts.append(expr[start:].strip())
    if any(not p for p in parts):
        raise ConditionError(f"empty operand of {op}")
    return parts


def strip_parens(expr: str) -> str:
    """Drop parentheses that wrap the whole expression."""
    expr = expr.strip()
    while expr.startswith("("):
        closes = [i for i, c, depth in _scan(expr) if c == ")" and depth == 0]
        if closes[0] != len(expr) - 1:
            break
        expr = expr[1:-1].strip()
    return expr


def pinned_repos(clause: str) -> set[str]:
    """The repos a clause pins with a top-level `assertion.repository == '<repo>'` term."""
    repos = set()
    for term in split_top(strip_parens(clause), "&&"):
        m = PIN.match(strip_parens(term))
        if m:
            repos.add(m.group(1) if m.group(1) is not None else m.group(2))
    return repos


def merge(repo: str, ours: str, current: str) -> tuple[str, list[str]]:
    """The condition with `ours` as this repo's only clause and every other repo's clause kept as written,
    and the kept clauses. Raises ConditionError for a clause that isn't pinned to exactly one repo, or that
    is pinned to another repo but names this one."""
    kept = []
    # CEL's `? :` binds more loosely than `||` and `&&`, so `pin && x ? true : true` admits every token while
    # its pin still looks like a top-level `&&` term. Refuse any conditional outside a string literal.
    if any(c == "?" for _, c, _ in _scan(current)):
        raise ConditionError(f"conditional operator (? :) in the condition: {current.strip()}")
    if current.strip():
        for clause in split_top(current, "||"):
            body = strip_parens(clause)
            repos = pinned_repos(body)
            if repos == {repo}:
                continue  # this repo's own clause: replaced by ours
            if len(repos) == 1 and repo not in body:
                kept.append(body)
                continue
            raise ConditionError(f"can't tell whose this clause is (it must pin assertion.repository to one "
                                 f"repo): {body}")
    if not kept:
        return ours, kept
    return " || ".join(f"({c})" for c in [ours, *kept]), kept


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: wif_condition.py <repo> <our clause> <current condition>", file=sys.stderr)
        return 2
    repo, ours, current = argv[1:]
    try:
        condition, kept = merge(repo, ours, current)
    except ConditionError as e:
        print(f"ERROR: the provider's condition: {e}", file=sys.stderr)
        print("Not changing it, because a rewrite could drop another repo's access. Fix the condition by hand.",
              file=sys.stderr)
        return 1
    for clause in kept:
        print(f"keeping {min(pinned_repos(clause))}'s clause: {clause}", file=sys.stderr)
    print(condition)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
