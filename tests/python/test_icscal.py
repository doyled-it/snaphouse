"""The ICS reader: parsing, recurrence expansion, caps, link allowlist and fetch.

Every calendar here is invented. The house zone is America/New_York so the
2026-03-08 spring-forward day can be exercised; "now" is injected.
"""

from __future__ import annotations

import random
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from snaphouse import icscal

TZ = ZoneInfo("America/New_York")
# Sunday 2026-03-08 10:00 EDT, the day clocks spring forward (02:00 -> 03:00).
NOW = datetime(2026, 3, 8, 10, 0, tzinfo=TZ)


def cal(*events: str, head: str = "") -> str:
    body = "".join(f"BEGIN:VEVENT\r\n{e.strip()}\r\nEND:VEVENT\r\n" for e in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//example//EN\r\n{head}{body}END:VCALENDAR\r\n"


def run(text, now=NOW):
    return icscal.parse_calendar(text, now=now, tz=TZ)


def shown(parsed):
    return [(e.title, e.start.isoformat(), e.end.isoformat(), e.all_day) for e in parsed.events]


# --------------------------------------------------------------------------- #
# plain events and time zones
# --------------------------------------------------------------------------- #


def test_tzid_event_today():
    p = run(cal("UID:a\nDTSTART;TZID=America/New_York:20260308T090000\n"
                "DTEND;TZID=America/New_York:20260308T093000\nSUMMARY:Standup"))
    assert p.valid
    assert shown(p) == [("Standup", "2026-03-08T09:00:00-04:00", "2026-03-08T09:30:00-04:00", False)]


def test_utc_event_is_shown_in_the_house_zone():
    p = run(cal("UID:a\nDTSTART:20260308T150000Z\nDTEND:20260308T160000Z\nSUMMARY:Call"))
    assert shown(p) == [("Call", "2026-03-08T11:00:00-04:00", "2026-03-08T12:00:00-04:00", False)]


def test_floating_event_is_house_local():
    p = run(cal("UID:a\nDTSTART:20260308T170000\nDTEND:20260308T180000\nSUMMARY:Dinner"))
    assert shown(p)[0][1] == "2026-03-08T17:00:00-04:00"


def test_other_zone_is_converted():
    p = run(cal("UID:a\nDTSTART;TZID=Europe/London:20260308T150000\nDTEND;TZID=Europe/London:20260308T160000\nSUMMARY:Sync"))
    # London is still on GMT on 8 March; New York is already on EDT.
    assert shown(p)[0][1] == "2026-03-08T11:00:00-04:00"


def test_unknown_tzid_falls_back_to_the_house_zone():
    p = run(cal("UID:a\nDTSTART;TZID=Nowhere/Invented:20260308T120000\nDTEND;TZID=Nowhere/Invented:20260308T130000\nSUMMARY:X"))
    assert shown(p)[0][1] == "2026-03-08T12:00:00-04:00"


def test_all_day_single_and_multi_day():
    p = run(cal(
        "UID:a\nDTSTART;VALUE=DATE:20260308\nDTEND;VALUE=DATE:20260309\nSUMMARY:Holiday",
        "UID:b\nDTSTART;VALUE=DATE:20260309\nSUMMARY:Trip day",
        "UID:c\nDTSTART;VALUE=DATE:20260305\nDTEND;VALUE=DATE:20260309\nSUMMARY:Long trip",
    ))
    # "Long trip" ends 9 March 00:00, so it still covers the 8th.
    assert [e.title for e in p.events] == ["Long trip", "Holiday", "Trip day"]
    assert all(e.all_day for e in p.events)
    assert shown(p)[1] == ("Holiday", "2026-03-08T00:00:00-05:00", "2026-03-09T00:00:00-04:00", True)


def test_window_is_today_and_tomorrow_only():
    p = run(cal(
        "UID:y\nDTSTART:20260307T100000\nDTEND:20260307T110000\nSUMMARY:Yesterday",
        "UID:t\nDTSTART:20260309T100000\nDTEND:20260309T110000\nSUMMARY:Tomorrow",
        "UID:d\nDTSTART:20260310T000000\nDTEND:20260310T010000\nSUMMARY:Day after",
        "UID:s\nDTSTART:20260307T230000\nDTEND:20260308T010000\nSUMMARY:Spans midnight",
    ))
    assert sorted(e.title for e in p.events) == ["Spans midnight", "Tomorrow"]


def test_events_are_sorted_by_start():
    p = run(cal(
        "UID:b\nDTSTART:20260309T090000\nDTEND:20260309T100000\nSUMMARY:B",
        "UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:A",
    ))
    assert [e.title for e in p.events] == ["A", "B"]


def test_duration_instead_of_dtend():
    p = run(cal("UID:a\nDTSTART:20260308T090000\nDURATION:PT1H30M\nSUMMARY:Long"))
    assert shown(p)[0][2] == "2026-03-08T10:30:00-04:00"


def test_cancelled_event_is_skipped():
    p = run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSTATUS:CANCELLED\nSUMMARY:Gone"))
    assert p.events == []


def test_line_unfolding_and_text_escapes():
    p = run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:Planning\r\n  and, review\\; \\n done"))
    assert p.events[0].title == "Planning and, review; done"


def test_alarm_properties_never_overwrite_the_event():
    ev = ("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:Real\n"
          "BEGIN:VALARM\nSUMMARY:Alarm text\nDTSTART:20260101T000000\nEND:VALARM")
    assert [e.title for e in run(cal(ev)).events] == ["Real"]


def test_missing_summary_gets_a_plain_title():
    assert run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000")).events[0].title == "(no title)"


def test_hostile_summary_is_one_short_clean_line():
    nasty = "A\\nB\x00\x07C\x1b[31mD" + "x" * 5000
    p = run(cal(f"UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:{nasty}"))
    title = p.events[0].title
    assert len(title) <= icscal.MAX_TITLE
    assert "\n" not in title and "\r" not in title
    assert all(ord(c) >= 32 for c in title)


# --------------------------------------------------------------------------- #
# recurrence
# --------------------------------------------------------------------------- #


def test_weekly_byday_with_exdate():
    ev = ("UID:w\nDTSTART;TZID=America/New_York:20260302T080000\nDTEND;TZID=America/New_York:20260302T090000\n"
          "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,SU\nEXDATE;TZID=America/New_York:20260309T080000\nSUMMARY:Run")
    p = run(cal(ev))
    # Sunday is not in the dtstart's own week start rule, but BYDAY lists it: 8 March is a Sunday
    # and its week (Monday start) began on 2 March, so it counts; Monday 9 March is excluded.
    assert [e.start.isoformat() for e in p.events] == ["2026-03-08T08:00:00-04:00"]


def test_weekly_default_day_and_interval():
    base = "UID:w\nDTSTART:20260301T080000\nDTEND:20260301T090000\nSUMMARY:Biweekly\n"
    assert [e.start.day for e in run(cal(base + "RRULE:FREQ=WEEKLY;INTERVAL=1")).events] == [8]
    # every second week from 1 March: 1, 15 March, so 8 March is skipped
    assert run(cal(base + "RRULE:FREQ=WEEKLY;INTERVAL=2")).events == []
    base2 = base.replace("20260301", "20260222")
    assert len(run(cal(base2 + "RRULE:FREQ=WEEKLY;INTERVAL=2")).events) == 1


def test_dst_change_day_keeps_local_wall_time():
    # 09:00 every Sunday in the New York zone: before the change the offset is -05:00, after it -04:00.
    ev = ("UID:w\nDTSTART;TZID=America/New_York:20260301T090000\nDTEND;TZID=America/New_York:20260301T100000\n"
          "RRULE:FREQ=WEEKLY\nSUMMARY:Sunday")
    p = run(cal(ev))
    assert shown(p) == [("Sunday", "2026-03-08T09:00:00-04:00", "2026-03-08T10:00:00-04:00", False)]


def test_event_inside_the_skipped_hour_does_not_crash():
    p = run(cal("UID:a\nDTSTART;TZID=America/New_York:20260308T023000\nDTEND;TZID=America/New_York:20260308T033000\nSUMMARY:Gap"))
    assert len(p.events) == 1


def test_daily_count_and_until():
    base = "UID:d\nDTSTART:20260306T070000\nDTEND:20260306T071500\nSUMMARY:Daily\n"
    assert run(cal(base + "RRULE:FREQ=DAILY;COUNT=2")).events == []  # 6 and 7 March only
    p = run(cal(base + "RRULE:FREQ=DAILY;COUNT=4"))
    assert [e.start.day for e in p.events] == [8, 9]
    p = run(cal(base + "RRULE:FREQ=DAILY;UNTIL=20260308T235959Z"))
    assert [e.start.day for e in p.events] == [8]
    p = run(cal(base + "RRULE:FREQ=DAILY;UNTIL=20260308"))
    assert [e.start.day for e in p.events] == [8]


def test_daily_count_three_includes_the_third():
    base = "UID:d\nDTSTART:20260306T070000\nDTEND:20260306T071500\nSUMMARY:Daily\n"
    assert [e.start.day for e in run(cal(base + "RRULE:FREQ=DAILY;COUNT=3")).events] == [8]


def test_monthly_by_monthday_by_ordinal_weekday_and_setpos():
    now = datetime(2026, 3, 11, 10, 0, tzinfo=TZ)  # window: 11 and 12 March
    day = "UID:m\nDTSTART:20260101T100000\nDTEND:20260101T110000\nSUMMARY:M\n"
    assert [e.start.day for e in run(cal(day + "RRULE:FREQ=MONTHLY;BYMONTHDAY=12"), now).events] == [12]
    # second Wednesday of March 2026 is the 11th
    assert [e.start.day for e in run(cal(day + "RRULE:FREQ=MONTHLY;BYDAY=2WE"), now).events] == [11]
    # last Thursday of March 2026 is the 26th (not in window); BYSETPOS=-1 picks the same
    assert run(cal(day + "RRULE:FREQ=MONTHLY;BYDAY=TH;BYSETPOS=-1"), now).events == []
    assert [e.start.day for e in run(cal(day + "RRULE:FREQ=MONTHLY;BYDAY=WE,TH;BYSETPOS=4"), now).events] == [12]
    # default day: the 1st of each month, not in this window
    assert run(cal(day + "RRULE:FREQ=MONTHLY"), now).events == []


def test_monthly_31st_skips_short_months():
    now = datetime(2026, 3, 31, 9, 0, tzinfo=TZ)
    ev = "UID:m\nDTSTART:20260131T100000\nDTEND:20260131T110000\nRRULE:FREQ=MONTHLY\nSUMMARY:End"
    assert [e.start.day for e in run(cal(ev), now).events] == [31]
    now = datetime(2026, 2, 27, 9, 0, tzinfo=TZ)
    assert run(cal(ev), now).events == []


def test_yearly():
    ev = "UID:y\nDTSTART;VALUE=DATE:20100309\nRRULE:FREQ=YEARLY\nSUMMARY:Birthday"
    p = run(cal(ev))
    assert shown(p)[0][3] is True and p.events[0].start.day == 9
    ev2 = "UID:y\nDTSTART;VALUE=DATE:20100301\nRRULE:FREQ=YEARLY;INTERVAL=3;BYMONTH=3;BYMONTHDAY=9\nSUMMARY:Odd"
    # 2010 + 3k never lands on 2026
    assert run(cal(ev2)).events == []


def test_override_moves_one_occurrence_and_exempts_the_original():
    master = ("UID:s\nDTSTART:20260306T090000\nDTEND:20260306T100000\nRRULE:FREQ=DAILY\nSUMMARY:Series")
    moved = ("UID:s\nRECURRENCE-ID:20260308T090000\nDTSTART:20260308T140000\nDTEND:20260308T150000\nSUMMARY:Series moved")
    p = run(cal(master, moved))
    assert [(e.title, e.start.hour) for e in p.events] == [("Series moved", 14), ("Series", 9)]
    assert [e.start.day for e in p.events] == [8, 9]


def test_cancelled_override_removes_the_occurrence():
    master = "UID:s\nDTSTART:20260306T090000\nDTEND:20260306T100000\nRRULE:FREQ=DAILY\nSUMMARY:Series"
    gone = "UID:s\nRECURRENCE-ID:20260308T090000\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSTATUS:CANCELLED\nSUMMARY:Series"
    assert [e.start.day for e in run(cal(master, gone)).events] == [9]


def test_override_moved_into_the_window_from_outside():
    master = "UID:s\nDTSTART:20260301T090000\nDTEND:20260301T100000\nRRULE:FREQ=WEEKLY\nSUMMARY:Weekly"
    moved = "UID:s\nRECURRENCE-ID:20260315T090000\nDTSTART:20260309T180000\nDTEND:20260309T190000\nSUMMARY:Early"
    assert [(e.title, e.start.day) for e in run(cal(master, moved)).events] == [("Weekly", 8), ("Early", 9)]


def test_multi_value_exdate_and_all_day_exdate():
    master = ("UID:s\nDTSTART:20260306T090000\nDTEND:20260306T100000\nRRULE:FREQ=DAILY\n"
              "EXDATE:20260308T090000,20260309T090000\nSUMMARY:S")
    assert run(cal(master)).events == []
    allday = "UID:a\nDTSTART;VALUE=DATE:20260306\nRRULE:FREQ=DAILY\nEXDATE;VALUE=DATE:20260308\nSUMMARY:A"
    assert [e.start.day for e in run(cal(allday)).events] == [9]


def test_old_series_reaches_the_window_quickly():
    ev = "UID:o\nDTSTART:19900101T090000\nDTEND:19900101T100000\nRRULE:FREQ=DAILY\nSUMMARY:Ancient"
    assert [e.start.day for e in run(cal(ev)).events] == [8, 9]


def test_unsupported_rule_shows_the_first_instance_only():
    ev = "UID:h\nDTSTART:20260308T090000\nDTEND:20260308T093000\nRRULE:FREQ=HOURLY;COUNT=5\nSUMMARY:Hourly"
    assert len(run(cal(ev)).events) == 1


def test_rule_occurrence_cap(monkeypatch):
    monkeypatch.setattr(icscal, "MAX_OCCURRENCES", 1)
    ev = "UID:d\nDTSTART:20260306T070000\nDTEND:20260306T071500\nRRULE:FREQ=DAILY\nSUMMARY:Daily"
    assert len(run(cal(ev)).events) == 1


def test_pathological_rules_finish_quickly_and_do_not_raise():
    months = ",".join(str(m) for m in range(1, 13))
    days = ",".join(str(d) for d in range(1, 32))
    evs = [
        f"UID:p{i}\nDTSTART:19000101T000000\nDTEND:19000101T010000\n"
        f"RRULE:FREQ=YEARLY;BYMONTH={months};BYMONTHDAY={days};COUNT=100000\nSUMMARY:P"
        for i in range(30)
    ] + ["UID:q\nDTSTART:20260308T000000\nRRULE:FREQ=DAILY;INTERVAL=99999999999\nSUMMARY:Q",
         "UID:r\nDTSTART:99990101T000000\nRRULE:FREQ=YEARLY;COUNT=50\nSUMMARY:R"]
    run(cal(*evs))


# --------------------------------------------------------------------------- #
# calendar color
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "line, want",
    [
        ("X-APPLE-CALENDAR-COLOR:#FF8800FF", "#ff8800"),
        ("X-APPLE-CALENDAR-COLOR:#1a2b3c", "#1a2b3c"),
        ("COLOR:turquoise", "#40e0d0"),
        ("COLOR:Rebeccapurple", "#663399"),
        ("COLOR:#f80", "#ff8800"),
        ("X-APPLE-CALENDAR-COLOR:not a color", None),
        ("COLOR:", None),
        ("X-OTHER:#112233", None),
    ],
)
def test_calendar_color(line, want):
    assert run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:E", head=line + "\r\n")).color == want


def test_event_level_color_is_ignored():
    p = run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:E\nCOLOR:red"))
    assert p.color is None


def test_apple_color_wins_over_rfc_color_when_both_present():
    head = "COLOR:red\r\nX-APPLE-CALENDAR-COLOR:#0000ff\r\n"
    assert run(cal(head=head)).color == "#0000ff"


# --------------------------------------------------------------------------- #
# malformed, oversized and random input
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("data", ["", "hello", "BEGIN:VCALENDAR", "BEGIN:VEVENT\nEND:VEVENT", b"\xff\xfe\x00\x01", None, 12])
def test_malformed_input_gives_no_events(data):
    p = run(data)
    assert p.events == []


def test_not_a_calendar_is_invalid_and_a_calendar_is_valid():
    assert run("hello").valid is False
    assert run(cal()).valid is True
    assert run("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x").valid is True  # truncated but a calendar


def test_event_with_a_bad_date_is_dropped_alone():
    p = run(cal("UID:a\nDTSTART:2026-03-08\nSUMMARY:Bad", "UID:b\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:Good"))
    assert [e.title for e in p.events] == ["Good"]


def test_oversized_body_is_refused():
    big = cal("UID:a\nDTSTART:20260308T090000\nSUMMARY:E") + "X-PAD:" + "a" * icscal.MAX_BODY_BYTES
    p = run(big)
    assert p.events == [] and p.valid is False


def test_event_count_cap():
    one = "BEGIN:VEVENT\r\nUID:{i}\r\nDTSTART:20260308T090000\r\nDTEND:20260308T100000\r\nSUMMARY:E\r\nEND:VEVENT\r\n"
    text = "BEGIN:VCALENDAR\r\n" + "".join(one.format(i=i) for i in range(icscal.MAX_EVENTS + 500)) + "END:VCALENDAR\r\n"
    assert len(run(text).events) == icscal.MAX_EVENTS


def test_deeply_nested_input_does_not_raise():
    run("BEGIN:VCALENDAR\r\n" + "BEGIN:VEVENT\r\n" * 50000)


SAMPLE = cal(
    "UID:s\nDTSTART;TZID=America/New_York:20260301T090000\nDTEND;TZID=America/New_York:20260301T100000\n"
    "RRULE:FREQ=WEEKLY;BYDAY=SU,MO;COUNT=20\nEXDATE:20260309T130000Z\nSUMMARY:Sample",
    "UID:s\nRECURRENCE-ID:20260308T140000Z\nDTSTART:20260308T150000Z\nSUMMARY:Moved",
    "UID:t\nDTSTART;VALUE=DATE:20260308\nDTEND;VALUE=DATE:20260310\nSUMMARY:All day",
    head="X-APPLE-CALENDAR-COLOR:#336699\r\n",
)


def test_fuzz_random_bytes_and_truncations_never_raise():
    rng = random.Random(7)
    for _ in range(300):
        blob = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 400)))
        run(blob)
    raw = SAMPLE.encode()
    for cut in range(0, len(raw), 3):
        run(raw[:cut])
    for _ in range(300):
        chars = list(SAMPLE)
        for _ in range(rng.randrange(1, 12)):
            chars[rng.randrange(len(chars))] = rng.choice("\r\n:;=,\\ \x00T0Z-/")
        run("".join(chars))


# --------------------------------------------------------------------------- #
# links and fetching
# --------------------------------------------------------------------------- #

GOOD = "https://calendar.google.com/calendar/ical/INVENTED/private-INVENTED/basic.ics"
PROTON = "https://calendar.proton.me/api/calendar/v1/url/INVENTED/calendar.ics?CacheKey=INVENTED"


def test_link_kinds():
    assert icscal.check_link(GOOD) == "google"
    assert icscal.check_link(PROTON) == "proton"


@pytest.mark.parametrize(
    "link",
    [
        "http://calendar.google.com/x.ics",
        "https://calendar.google.com.evil.example/x.ics",
        "https://evil.example/calendar.google.com/x.ics",
        "https://user:pw@calendar.google.com/x.ics",
        "https://calendar.google.com@evil.example/x.ics",
        "https://calendar.google.com:8443/x.ics",
        "https://www.calendar.google.com/x.ics",
        "https://127.0.0.1/x.ics",
        "https://localhost/x.ics",
        "webcal://calendar.google.com/x.ics",
        "file:///etc/passwd",
        "ftp://calendar.google.com/x.ics",
        "https://calendar.google.com\\@evil.example/x.ics",
        "https://calendar.google.com/x.ics\r\nHost: evil.example",
        "",
        "   ",
        None,
        5,
        "https://" + "a" * 5000 + ".calendar.google.com/x.ics",
        "https://calendar.google.com/" + "a" * 5000,
    ],
)
def test_other_links_are_refused(link):
    with pytest.raises(icscal.LinkRefused) as exc:
        icscal.check_link(link)
    assert "evil" not in str(exc.value)


def test_uppercase_host_and_default_port_are_fine():
    assert icscal.check_link("https://CALENDAR.GOOGLE.COM:443/x.ics") == "google"


class Script:
    """A fake single-hop getter: replies per URL, records the URLs asked."""

    def __init__(self, replies):
        self.replies = replies
        self.asked = []

    def __call__(self, url, timeout, max_bytes):
        self.asked.append(url)
        reply = self.replies[url]
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_fetch_returns_the_body():
    getter = Script({GOOD: (200, {}, b"BEGIN:VCALENDAR")})
    assert icscal.fetch(GOOD, getter=getter) == b"BEGIN:VCALENDAR"


def test_fetch_follows_redirects_within_the_allowlist():
    other = "https://calendar.google.com/second.ics"
    getter = Script({GOOD: (302, {"location": "/second.ics"}, b""), other: (200, {}, b"ok")})
    assert icscal.fetch(GOOD, getter=getter) == b"ok"
    assert getter.asked == [GOOD, other]


@pytest.mark.parametrize(
    "location",
    ["https://evil.example/x.ics", "http://calendar.google.com/x.ics", "https://calendar.proton.me.evil.example/", "file:///etc/passwd", ""],
)
def test_fetch_refuses_redirects_off_the_allowlist(location):
    getter = Script({GOOD: (302, {"location": location}, b"")})
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, getter=getter)
    assert exc.value.code == "redirect"
    assert getter.asked == [GOOD]
    assert "evil" not in str(exc.value) and "INVENTED" not in str(exc.value)


def test_fetch_follows_at_most_three_redirects():
    urls = [f"https://calendar.google.com/hop{i}.ics" for i in range(6)]
    replies = {GOOD: (301, {"location": urls[0]}, b"")}
    for i, u in enumerate(urls):
        replies[u] = (301, {"location": urls[i + 1] if i + 1 < len(urls) else GOOD}, b"")
    getter = Script(replies)
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, getter=getter)
    assert exc.value.code == "redirect"
    assert len(getter.asked) == 4  # the original plus three hops
    ok = Script({GOOD: (301, {"location": urls[0]}, b""), urls[0]: (301, {"location": urls[1]}, b""),
                 urls[1]: (301, {"location": urls[2]}, b""), urls[2]: (200, {}, b"x")})
    assert icscal.fetch(GOOD, getter=ok) == b"x"


def test_fetch_error_codes_and_status_class():
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, getter=Script({GOOD: (404, {}, b"secret body")}))
    assert exc.value.code == "status" and exc.value.status_class == "4xx"
    assert "secret" not in str(exc.value)
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, getter=Script({GOOD: (503, {}, b"")}))
    assert exc.value.status_class == "5xx"
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, getter=Script({GOOD: OSError(f"boom {GOOD}")}))
    assert exc.value.code == "network" and "INVENTED" not in str(exc.value)
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, getter=Script({GOOD: (200, {}, b"x" * (icscal.MAX_BODY_BYTES + 1))}))
    assert exc.value.code == "size"


def test_fetch_refuses_a_bad_link_before_any_request():
    getter = Script({})
    with pytest.raises(icscal.LinkRefused):
        icscal.fetch("https://evil.example/x.ics", getter=getter)
    assert getter.asked == []


def test_http_getter_sends_no_cookies_and_names_the_repo(monkeypatch):
    seen = {}

    class FakeResponse:
        status = 200

        def getheaders(self):
            return [("Set-Cookie", "a=b"), ("Location", "")]

        def __init__(self):
            self.sent = False

        def read1(self, n):
            if self.sent:
                return b""
            self.sent = True
            return b"BEGIN:VCALENDAR"

    class FakeConn:
        def __init__(self, host, port=None, timeout=None, **kw):
            seen["host"], seen["timeout"] = host, timeout

        def request(self, method, path, headers=None):
            seen["method"], seen["path"], seen["headers"] = method, path, headers

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(icscal.http.client, "HTTPSConnection", FakeConn)
    status, headers, body = icscal.http_get(GOOD, 10.0, 100)
    assert (status, body) == (200, b"BEGIN:VCALENDAR")
    assert seen["host"] == "calendar.google.com" and seen["method"] == "GET"
    sent = {k.lower(): v for k, v in seen["headers"].items()}
    assert "cookie" not in sent
    assert "github.com/doyled-it/snaphouse" in sent["user-agent"]
    assert seen["timeout"] <= 10.0


# --------------------------------------------------------------------------- #
# fix round 1: hostile rule cost, DTSTART first, total fetch deadline
# --------------------------------------------------------------------------- #

import socket
import time


def _hostile_yearly(copies=120):
    rule = ("RRULE:FREQ=YEARLY;COUNT=999999;BYMONTH=1,2,3,4,5,6,7,8,9,10,11,12;"
            "BYDAY=MO,TU,WE,TH,FR,SA,SU;BYSETPOS=1")
    return [f"UID:h{i}\nDTSTART:00010101T100000Z\nDTEND:00010101T110000Z\n{rule}\nSUMMARY:Hostile"
            for i in range(copies)]


def test_hostile_yearly_calendar_parses_quickly_and_later_events_survive():
    text = cal(*_hostile_yearly(),
               "UID:ok\nDTSTART:20260308T130000\nDTEND:20260308T140000\nRRULE:FREQ=DAILY\nSUMMARY:Ordinary")
    assert len(text) > 20_000
    started = time.monotonic()
    parsed = run(text)
    assert time.monotonic() - started < 3.0
    assert parsed.steps <= icscal.STEP_BUDGET + icscal.MAX_EVENTS * icscal.FLOOR_BUDGET
    assert [e.title for e in parsed.events if e.title == "Ordinary"] == ["Ordinary", "Ordinary"]


def test_each_event_has_its_own_budget():
    daily = "UID:d{i}\nDTSTART:19000101T090000\nDTEND:19000101T091500\nRRULE:FREQ=DAILY;COUNT=99999999\nSUMMARY:Old{i}"
    ok = "UID:ok\nDTSTART:20260306T100000\nDTEND:20260306T101500\nRRULE:FREQ=DAILY\nSUMMARY:Ordinary"
    parsed = run(cal(*[daily.format(i=i) for i in range(5)], ok))
    assert "Ordinary" in [e.title for e in parsed.events]
    assert parsed.steps <= icscal.STEP_BUDGET + icscal.MAX_EVENTS * icscal.FLOOR_BUDGET


def test_one_rule_cannot_spend_more_than_its_share(monkeypatch):
    monkeypatch.setattr(icscal, "EVENT_BUDGET", 50)
    ev = "UID:d\nDTSTART:20260306T070000\nDTEND:20260306T071500\nRRULE:FREQ=DAILY;COUNT=99999\nSUMMARY:Daily"
    assert run(cal(ev)).steps <= 60


def test_calendar_budget_spent_leaves_first_instances_not_nothing(monkeypatch):
    monkeypatch.setattr(icscal, "STEP_BUDGET", 10)
    evs = [f"UID:u{i}\nDTSTART:20260308T0{i}0000\nDTEND:20260308T0{i}3000\nRRULE:FREQ=DAILY;COUNT=99999\nSUMMARY:E{i}"
           for i in range(1, 6)]
    assert {e.title for e in run(cal(*evs)).events} == {f"E{i}" for i in range(1, 6)}


def test_dtstart_is_the_first_occurrence_even_when_the_rule_does_not_match_it():
    # 6 March 2026 is a Friday; the rule asks for Saturdays. RFC 5545: DTSTART still counts.
    ev = ("UID:w\nDTSTART;TZID=America/New_York:20260306T090000\nDTEND;TZID=America/New_York:20260306T100000\n"
          "RRULE:FREQ=WEEKLY;BYDAY=SA;COUNT={n}\nSUMMARY:Odd")
    now = datetime(2026, 3, 6, 8, 0, tzinfo=TZ)
    assert [e.start.day for e in run(cal(ev.format(n=1)), now).events] == [6]
    assert [e.start.day for e in run(cal(ev.format(n=2)), now).events] == [6, 7]
    # A matching DTSTART is not counted twice.
    ok = ev.replace("20260306", "20260307").format(n=1)
    assert [e.start.day for e in run(cal(ok), now).events] == [7]


def test_dtstart_first_occurrence_respects_exdate():
    ev = ("UID:w\nDTSTART:20260306T090000\nDTEND:20260306T100000\nRRULE:FREQ=WEEKLY;BYDAY=SA\n"
          "EXDATE:20260306T090000\nSUMMARY:Odd")
    now = datetime(2026, 3, 6, 8, 0, tzinfo=TZ)
    assert [e.start.day for e in run(cal(ev), now).events] == [7]


class _Drip:
    """A local HTTP server that sends headers then one byte every 50 ms, never finishing."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.hold_headers = False
        import threading

        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        conn, _ = self.sock.accept()
        try:
            conn.recv(4096)
            if self.hold_headers:
                time.sleep(30)
                return
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000000\r\n\r\n")
            for _ in range(600):
                conn.sendall(b"x")
                time.sleep(0.05)
        except OSError:
            pass
        finally:
            conn.close()


def _local_connection(monkeypatch, port):
    monkeypatch.setattr(
        icscal.http.client, "HTTPSConnection",
        lambda host, timeout=None, **kw: icscal.http.client.HTTPConnection("127.0.0.1", port, timeout=timeout),
    )


def test_a_drip_feed_ends_at_the_total_deadline(monkeypatch):
    server = _Drip()
    _local_connection(monkeypatch, server.port)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        icscal.http_get(GOOD, 0.6, icscal.MAX_BODY_BYTES)
    assert time.monotonic() - started < 2.5


def test_a_server_that_never_sends_headers_ends_at_the_deadline(monkeypatch):
    server = _Drip()
    server.hold_headers = True
    _local_connection(monkeypatch, server.port)
    started = time.monotonic()
    with pytest.raises((TimeoutError, OSError)):
        icscal.http_get(GOOD, 0.6, icscal.MAX_BODY_BYTES)
    assert time.monotonic() - started < 2.5


def test_fetch_reports_a_drip_as_a_timeout(monkeypatch):
    server = _Drip()
    _local_connection(monkeypatch, server.port)
    started = time.monotonic()
    with pytest.raises(icscal.FetchError) as exc:
        icscal.fetch(GOOD, timeout=0.6)
    assert exc.value.code == "timeout"
    assert time.monotonic() - started < 2.5


# --------------------------------------------------------------------------- #
# fix round 2: token lists, the raw event cap, connect budget, COUNT jump
# --------------------------------------------------------------------------- #


def _big_rule_event(rule: str, extra: str = "") -> str:
    return f"UID:big\nDTSTART:20000101T090000\nDTEND:20000101T093000\n{extra}RRULE:{rule}\nSUMMARY:Big"


@pytest.mark.parametrize(
    "rule, extra",
    [
        ("FREQ=DAILY;COUNT=99999999;BYDAY=" + ",".join(["MO"] * 250_000), ""),
        ("FREQ=WEEKLY;COUNT=99999999;BYMONTHDAY=" + ",".join(["1"] * 250_000), ""),
        ("FREQ=MONTHLY;COUNT=99999999;BYMONTHDAY=1,2,3;BYSETPOS=" + ",".join(["1"] * 200_000), ""),
        ("FREQ=DAILY;BYDAY=" + ",".join(["MO"] * 250_000), "DURATION:P399D\n"),
    ],
)
def test_huge_repeated_token_lists_cost_almost_nothing(rule, extra):
    text = cal(_big_rule_event(rule, extra), "UID:ok\nDTSTART:20260308T130000\nDTEND:20260308T140000\nRRULE:FREQ=DAILY\nSUMMARY:Ordinary")
    started = time.monotonic()
    parsed = run(text)
    assert time.monotonic() - started < 1.5
    assert [e.title for e in parsed.events].count("Ordinary") == 2


def test_rule_token_lists_are_reduced_to_distinct_values():
    rule = icscal._parse_rule("FREQ=WEEKLY;BYDAY=MO,MO,TU,MO;BYMONTH=3,3;BYMONTHDAY=1,1,2;BYSETPOS=1,1")
    assert [wd for _, wd in rule.byday] == [0, 1]
    assert rule.bymonth == [3] and rule.bymonthday == [1, 2] and rule.bysetpos == [1]


def test_an_overlong_rule_line_is_dropped_to_the_first_instance():
    assert icscal._parse_rule("FREQ=DAILY;BYDAY=" + ",".join(["MO"] * 5000)) is None


def test_setpos_list_length_is_charged_every_period(monkeypatch):
    monkeypatch.setattr(icscal, "EVENT_BUDGET", 2000)
    rule = "FREQ=DAILY;COUNT=99999;BYSETPOS=" + ",".join(str(i) for i in range(1, 401))
    parsed = run(cal(_big_rule_event(rule)))
    assert parsed.steps <= 2000 + 5


def test_thousands_of_old_events_never_hide_todays():
    old = ("BEGIN:VEVENT\r\nUID:o{i}\r\nDTSTART:20150101T090000\r\nDTEND:20150101T100000\r\n"
           "SUMMARY:Old\r\nEND:VEVENT\r\n")
    today = "BEGIN:VEVENT\r\nUID:t\r\nDTSTART:20260308T130000\r\nDTEND:20260308T140000\r\nSUMMARY:Today\r\nEND:VEVENT\r\n"
    weekly = ("BEGIN:VEVENT\r\nUID:w\r\nDTSTART:20240101T080000\r\nDTEND:20240101T090000\r\n"
              "RRULE:FREQ=DAILY\r\nSUMMARY:Daily\r\nEND:VEVENT\r\n")
    text = ("BEGIN:VCALENDAR\r\n" + "".join(old.format(i=i) for i in range(icscal.MAX_EVENTS + 1000))
            + today + weekly + "END:VCALENDAR\r\n")
    titles = [e.title for e in run(text).events]
    assert "Today" in titles and titles.count("Daily") == 2
    assert "Old" not in titles


def test_the_scan_has_a_time_budget_and_never_raises(monkeypatch):
    monkeypatch.setattr(icscal, "SCAN_DEADLINE_S", 0.0)
    parsed = run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:E"))
    assert isinstance(parsed.events, list)


def test_a_rule_that_hits_its_budget_is_flagged(monkeypatch):
    monkeypatch.setattr(icscal, "EVENT_BUDGET", 50)
    rule = "FREQ=DAILY;COUNT=99999;BYDAY=MO,TU,WE,TH,FR,SA,SU"
    assert run(cal(_big_rule_event(rule))).truncated is True
    assert run(cal("UID:a\nDTSTART:20260308T090000\nDTEND:20260308T100000\nSUMMARY:E")).truncated is False


def test_count_series_without_filters_jump_to_the_window():
    series = ("UID:s{i}\nDTSTART:20150101T090000\nDTEND:20150101T093000\n"
              "RRULE:FREQ={f};COUNT={n}\nSUMMARY:Series{i}")
    evs = [series.format(i=i, f="DAILY", n=5000) for i in range(300)]
    parsed = run(cal(*evs))
    assert len({e.title for e in parsed.events}) == 300
    assert parsed.steps < 20_000 and not parsed.truncated
    # COUNT that ended before the window shows nothing, and one exactly spanning it still does.
    ended = series.format(i=0, f="DAILY", n=3000)
    assert run(cal(ended)).events == []
    # 2015-01-01 plus 4084 days is 2026-03-08, so the 4085th occurrence is the last one in the window.
    assert run(cal(series.format(i=0, f="DAILY", n=4084))).events == []
    assert [e.start.day for e in run(cal(series.format(i=0, f="DAILY", n=4085))).events] == [8]
    for freq, n_hit in (("WEEKLY", 584), ("MONTHLY", 135)):
        ev = series.format(i=0, f=freq, n=n_hit + 3)
        assert run(cal(ev)).steps < 100


def test_connect_time_is_shared_across_addresses(monkeypatch):
    class Dead:
        def __init__(self, *a, **kw):
            self.t = None

        def settimeout(self, t):
            self.t = t

        def connect(self, addr):
            time.sleep(self.t)
            raise socket.timeout("blackholed")

        def close(self):
            pass

        def shutdown(self, how):
            pass

    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.%d" % i, 443)) for i in (1, 2, 3)]
    monkeypatch.setattr(icscal, "_resolve", lambda host, port, remaining: infos)
    monkeypatch.setattr(icscal.socket, "socket", Dead)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        icscal.http_get(GOOD, 1.0, icscal.MAX_BODY_BYTES)
    assert time.monotonic() - started < 1.6


def test_dns_resolution_is_bounded_by_the_deadline(monkeypatch):
    monkeypatch.setattr(icscal.socket, "getaddrinfo", lambda *a, **kw: time.sleep(5))
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        icscal.http_get(GOOD, 0.5, icscal.MAX_BODY_BYTES)
    assert time.monotonic() - started < 1.5
