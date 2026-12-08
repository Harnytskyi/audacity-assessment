#!/usr/bin/env python3
"""Restaurant bill splitter that reads its data from files.

Usage:
    python3 split_bill.py [receipt.txt] [group-chat.md]

receipt.txt    - one item per line, name followed by price, e.g.
                     Margherita pizza ........ 12.50
                     2x Beer 3.00 6.00          (qty, unit price, line total)
                 Lines for subtotal / tax / VAT / service / tip / discount / total
                 are recognised and not treated as items.

group-chat.md  - chat messages, one per line, e.g.
                     Anna: I had the margherita and a beer
                     **Bob**: pasta for me
                     [21:05] Carl: same as Anna
                     12/08/26, 21:07 - Dina: shared the tiramisu
                 The sender is the person who ate the dish mentioned in the message.

How it works:
- Dish names in messages are matched against receipt items by keywords.
- Anything ambiguous, unclaimed or wrong can be fixed in a review step.
- A shared item is split equally between everyone who ate it.
- Tax/service fees, the discount and the tip are spread proportionally to each
  person's food subtotal (the tip is based on the full price, before discount).
"""

import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
CURRENCY = "$€£₴¥₽₹"

STOP_WORDS = {
    "the", "and", "with", "without", "of", "a", "an", "in", "on", "for", "to",
    "large", "small", "medium", "big", "extra", "side", "portion", "porc",
}

KEYWORDS = [  # (kind, regex) - checked in this order
    ("subtotal", re.compile(r"\bsub\s*-?\s*total\b", re.I)),
    ("total", re.compile(r"\b(grand\s+)?total\b|\bamount\s+due\b|\bto\s+pay\b", re.I)),
    ("tip", re.compile(r"\btips?\b|\bgratuity\b", re.I)),
    ("discount", re.compile(r"\bdiscount\b|\bpromo\b|\bcoupon\b|\bvoucher\b", re.I)),
    ("fee", re.compile(r"\btax\b|\bvat\b|\bservice\b|\bcover\b|\bfee\b|\bcharge\b", re.I)),
]


# ----------------------------------------------------------------- helpers
def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def to_decimal(text):
    try:
        return Decimal(text.replace(",", "."))
    except InvalidOperation:
        return None


def ask_decimal(prompt, allow_percent=False, default=None):
    """Ask for a non-negative number (optionally 'NN%'). Empty -> default."""
    while True:
        raw = input(prompt).strip().replace(",", ".")
        if not raw and default is not None:
            return (default, False) if allow_percent else default
        is_percent = allow_percent and raw.endswith("%")
        if is_percent:
            raw = raw[:-1].strip()
        try:
            value = Decimal(raw)
            if value < 0:
                raise InvalidOperation
        except InvalidOperation:
            print("  Please enter a valid number" + (" (e.g. 12.5 or 10%)." if allow_percent else "."))
            continue
        return (value, is_percent) if allow_percent else value


def ask_yes_no(prompt, default=False):
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        raw = input(prompt + suffix).strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("  Please answer y or n.")


def read_lines(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        sys.exit(f"Error: file not found: {path}")
    except UnicodeDecodeError:
        with open(path, encoding="latin-1") as f:
            return f.read().splitlines()


# ----------------------------------------------------------------- receipt
LINE_RE = re.compile(
    r"^(?P<name>.*?[^\W\d_].*?)[\s.:_\-]*"
    r"(?:(?P<unit>-?\d+(?:[.,]\d+)?)\s+)?"
    r"(?P<price>-?\d+(?:[.,]\d+)?)\s*$"
)
QTY_PREFIX = re.compile(r"^\s*(\d+)\s*[xX×]\s*")
QTY_SUFFIX = re.compile(r"\s*[xX×]\s*(\d+)\s*$")


def parse_receipt(path):
    items = []          # dicts: name, price (one unit)
    info = {"total": None, "subtotal": None, "tip": None, "discount": None, "fees": Decimal("0")}
    skipped = []

    for raw in read_lines(path):
        line = raw.strip().lstrip("-*•#> ").strip()
        line = re.sub(f"[{re.escape(CURRENCY)}]", "", line)
        line = re.sub(r"\b(USD|EUR|GBP|UAH|грн)\b", "", line, flags=re.I).strip()
        if not line:
            continue
        m = LINE_RE.match(line)
        if not m:
            skipped.append(raw)
            continue
        name = m.group("name").strip(" .:_-")
        price = to_decimal(m.group("price"))
        unit = to_decimal(m.group("unit")) if m.group("unit") else None
        if price is None or not name:
            skipped.append(raw)
            continue

        kind = next((k for k, rx in KEYWORDS if rx.search(name)), None)
        if kind == "fee":
            info["fees"] += abs(price)
        elif kind in ("subtotal", "total", "tip"):
            info[kind] = abs(price)
        elif kind == "discount":
            info["discount"] = abs(price)
        elif price < 0:
            skipped.append(raw)
        else:
            qty = 1
            qm = QTY_PREFIX.match(name)
            if qm:
                qty, name = int(qm.group(1)), name[qm.end():].strip()
            else:
                qm = QTY_SUFFIX.search(name)
                if qm:
                    qty, name = int(qm.group(1)), name[:qm.start()].strip()
            qty = max(qty, 1)
            # With a quantity, the last number is the line total.
            for n in range(1, qty + 1):
                label = name if qty == 1 else f"{name} #{n}"
                items.append({"name": label, "base": name, "price": money(price / qty)})
            if qty > 1:
                diff = money(price) - sum((money(price / qty) for _ in range(qty)), Decimal("0"))
                items[-1]["price"] += diff
    return items, info, skipped


# ------------------------------------------------------------- group chat
TIMESTAMP_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*|\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4},?\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:[AP]M)?\s*-\s*)",
    re.I,
)
CHAT_RE = re.compile(r"^[\s>*_\-]*\**\s*(?P<who>[^:*\[\]\n]{1,40}?)\s*\**\s*:\s*\**\s*(?P<msg>\S.*)$")


def parse_chat(path):
    messages = []   # [sender, text]
    for raw in read_lines(path):
        if not raw.strip():
            continue
        line = TIMESTAMP_RE.sub("", raw)
        m = CHAT_RE.match(line)
        if m and not m.group("who").strip().lower().startswith(("http", "#")):
            messages.append([m.group("who").strip(), m.group("msg").strip()])
        elif messages:                       # continuation of previous message
            messages[-1][1] += " " + raw.strip()
    return messages


def tokens(text):
    out = set()
    for w in re.findall(r"[^\W_]+", text.lower()):
        if len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        out.add(w)
    return out


def item_keywords(base_name):
    return {t for t in tokens(base_name) if len(t) >= 3 and t not in STOP_WORDS and not t.isdigit()}


def match_items(items, messages):
    """Returns (eaters, ambiguous).
    eaters: {item_index: [names]}; ambiguous: [(sender, text, [item indexes])]."""
    keys = [item_keywords(it["base"]) for it in items]
    groups = {}                               # base name -> [item indexes] (units)
    for i, it in enumerate(items):
        groups.setdefault(it["base"], []).append(i)

    eaters = {i: [] for i in range(len(items))}
    claimed = {}                              # (sender, base) -> done
    counters = {}                             # base -> how many claimers so far
    ambiguous = []

    def claim(sender, base):
        if claimed.get((sender, base)):
            return
        claimed[(sender, base)] = True
        units = groups[base]
        k = counters.get(base, 0)
        counters[base] = k + 1
        eaters[units[k % len(units)]].append(sender)

    for sender, text in messages:
        mt = tokens(text)
        # Which keywords of each item appear in the message?
        hits = {}
        for base, units in groups.items():
            h = frozenset(keys[units[0]] & mt)
            if h:
                hits[base] = h
        # Drop items whose matched keywords are only part of another item's match
        # (e.g. "margherita pizza" beats "pizza" for the word "margherita").
        hits = {b: h for b, h in hits.items()
                if not any(h < other for other in hits.values())}
        # Items with identical matched keywords can't be told apart (e.g. "pizza"
        # matching two pizzas) -> ask. Everything else is claimed directly.
        by_hit = {}
        for b, h in hits.items():
            by_hit.setdefault(h, []).append(b)
        for bases in by_hit.values():
            if len(bases) == 1:
                claim(sender, bases[0])
            else:
                ambiguous.append((sender, text, [groups[b][0] for b in bases]))
    return eaters, ambiguous, groups, claim


# ------------------------------------------------------------------- main
def pick_numbers(prompt, upper):
    while True:
        raw = input(prompt).strip()
        if not raw:
            return []
        try:
            nums = sorted({int(x) for x in re.split(r"[,\s]+", raw) if x})
        except ValueError:
            print("  Enter numbers like: 1,3")
            continue
        if all(1 <= n <= upper for n in nums):
            return nums
        print(f"  Numbers must be between 1 and {upper}.")


def pick_names(prompt, participants):
    lookup = {p.lower(): p for p in participants}
    while True:
        raw = input(prompt).strip()
        if raw.lower() == "all":
            return list(participants)
        names = [n.strip() for n in raw.split(",") if n.strip()]
        if names and all(n.lower() in lookup for n in names):
            return [lookup[n.lower()] for n in dict.fromkeys(x.lower() for x in names)]
        print(f"  Use names from: {', '.join(participants)} (or 'all').")


def show_assignments(items, eaters):
    print("\nWho ate what:")
    for i, it in enumerate(items):
        who = ", ".join(eaters[i]) if eaters[i] else "-- NOBODY --"
        print(f"  {i + 1:>2}. {it['name']:<28} {it['price']:>8}   {who}")


def main():
    receipt_path = sys.argv[1] if len(sys.argv) > 1 else "receipt.txt"
    chat_path = sys.argv[2] if len(sys.argv) > 2 else "group-chat.md"

    print("=== Restaurant bill splitter ===")
    items, info, skipped = parse_receipt(receipt_path)
    messages = parse_chat(chat_path)

    if not items:
        sys.exit(f"No items found in {receipt_path}. Expected lines like: 'Pizza 12.50'.")
    if not messages:
        sys.exit(f"No chat messages found in {chat_path}. Expected lines like: 'Anna: I had the pizza'.")

    print(f"\nRead {len(items)} item(s) from {receipt_path} and {len(messages)} message(s) from {chat_path}.")
    if skipped:
        print("Receipt lines I could not read (ignored):")
        for s in skipped:
            print(f"   {s!r}")

    # Participants = chat senders (confirm / edit)
    senders = list(dict.fromkeys(s for s, _ in messages))
    print(f"\nParticipants found in the chat: {', '.join(senders)}")
    raw = input("Press Enter to accept, or type the full list (comma-separated): ").strip()
    participants = [n.strip() for n in raw.split(",") if n.strip()] if raw else senders
    if len(set(p.lower() for p in participants)) != len(participants) or len(participants) < 2:
        sys.exit("Need at least two unique participants.")
    lookup = {p.lower(): p for p in participants}

    # Automatic matching, keeping only known participants
    messages = [(lookup[s.lower()], t) for s, t in messages if s.lower() in lookup]
    eaters, ambiguous, groups, claim = match_items(items, messages)

    # Resolve ambiguous messages
    for sender, text, cand in ambiguous:
        print(f"\n{sender} wrote: \"{text}\"")
        print("  That could match several items:")
        for n, i in enumerate(cand, 1):
            print(f"   {n}. {items[i]['base']} ({items[i]['price']})")
        for n in pick_numbers("  Which did they eat? (numbers, Enter = none): ", len(cand)):
            claim(sender, items[cand[n - 1]]["base"])

    # Review / fix
    while True:
        show_assignments(items, eaters)
        raw = input("\nChange an item? Enter its number (or Enter to continue): ").strip()
        if not raw:
            unclaimed = [i for i in range(len(items)) if not eaters[i]]
            if not unclaimed:
                break
            for i in unclaimed:
                print(f"\nNobody claimed '{items[i]['name']}' ({items[i]['price']}).")
                if ask_yes_no("  Split it equally between everyone?", default=True):
                    eaters[i] = list(participants)
                else:
                    eaters[i] = pick_names(f"  Who ate it? ({', '.join(participants)}): ", participants)
            continue
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            i = int(raw) - 1
            eaters[i] = pick_names(
                f"  Who ate '{items[i]['name']}'? ({', '.join(participants)}, or 'all'): ", participants
            )
        else:
            print("  Not a valid item number.")

    # Money
    items_sum = sum((it["price"] for it in items), Decimal("0"))
    fees = money(info["fees"])
    print(f"\nItems total: {items_sum}" + (f"   Fees/tax on receipt: {fees}" if fees else ""))

    tip_default = info["tip"] if info["tip"] is not None else Decimal("0")
    tip_val, tip_pct = ask_decimal(
        f"Tip left (amount or %, Enter = {tip_default}{' from receipt' if info['tip'] is not None else ''}): ",
        allow_percent=True, default=tip_default,
    )
    tip = money(items_sum * tip_val / 100) if tip_pct else money(tip_val)

    disc_default = info["discount"] if info["discount"] is not None else Decimal("0")
    disc_val, disc_pct = ask_decimal(
        f"Discount (amount or %, Enter = {disc_default}{' from receipt' if info['discount'] is not None else ''}): ",
        allow_percent=True, default=disc_default,
    )
    discount = money(items_sum * disc_val / 100) if disc_pct else money(disc_val)
    discount = min(discount, items_sum + fees)

    bill_before_tip = items_sum + fees - discount
    grand_total = money(bill_before_tip + tip)

    if info["total"] is not None:
        printed = info["total"]
        if printed not in (money(bill_before_tip), grand_total):
            print(f"\nWarning: the total printed on the receipt ({printed}) differs from the computed "
                  f"{money(bill_before_tip)} (without tip) / {grand_total} (with tip).")
            print("Check the receipt for missing items, fees or a discount.")

    # Split
    subtotal = {p: Decimal("0") for p in participants}
    breakdown = {p: [] for p in participants}
    for i, it in enumerate(items):
        share = it["price"] / len(eaters[i])
        for p in eaters[i]:
            subtotal[p] += share
            tag = f" (1/{len(eaters[i])})" if len(eaters[i]) > 1 else ""
            breakdown[p].append(f"{it['name']}{tag}: {money(share)}")

    sub_sum = sum(subtotal.values(), Decimal("0"))
    results = {}
    for p in participants:
        w = subtotal[p] / sub_sum
        results[p] = {
            "food": money(subtotal[p]),
            "fees": money(fees * w),
            "discount": money(discount * w),
            "tip": money(tip * w),
        }
        r = results[p]
        r["total"] = r["food"] + r["fees"] - r["discount"] + r["tip"]

    rounding = grand_total - sum((r["total"] for r in results.values()), Decimal("0"))
    biggest = max(participants, key=lambda p: results[p]["total"])
    if rounding:
        results[biggest]["total"] += rounding

    # Report
    line = "=" * 50
    print(f"\n{line}\nSUMMARY\n{line}")
    print(f"Items:     {items_sum}")
    if fees:
        print(f"Fees/tax: +{fees}")
    print(f"Discount: -{discount}")
    print(f"Tip:      +{tip}")
    print(f"TO PAY:    {grand_total}")

    for p in participants:
        r = results[p]
        print(f"\n--- {p} ---")
        for l in breakdown[p] or ["(nothing)"]:
            print(f"  {l}")
        print(f"  Food:      {r['food']}")
        if fees:
            print(f"  Fees/tax: +{r['fees']}")
        print(f"  Discount: -{r['discount']}")
        print(f"  Tip:      +{r['tip']}")
        print(f"  {p} pays: {r['total']}")

    if rounding:
        print(f"\n(Rounding of {rounding} was added to {biggest}'s share.)")

    print(f"\n{line}\nWHO PAYS WHAT")
    for p in participants:
        print(f"  {p:<20} {results[p]['total']}")
    print(f"  {'TOTAL':<20} {sum((r['total'] for r in results.values()), Decimal('0'))}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")