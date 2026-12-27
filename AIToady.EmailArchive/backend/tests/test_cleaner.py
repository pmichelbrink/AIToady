from app.cleaner import SignatureStats, clean_message, html_to_text, strip_quoted, strip_signature


def test_gmail_reply_header_and_quotes_are_removed():
    text = ("Sounds good, see you then.\n\nOn Mon, Jan 1, 2024 at 10:00 AM Alice <alice@example.com> wrote:\n"
            "> Lunch on Friday?\n> Alice")
    body, removed = strip_quoted(text)
    assert body == "Sounds good, see you then."
    assert removed


def test_wrapped_reply_header_is_detected():
    text = ("Yes.\n\nOn Mon, Jan 1, 2024 at 10:00 AM Alice Example\n<alice@example.com> wrote:\n\n"
            "Earlier text without quote markers")
    assert strip_quoted(text)[0] == "Yes."


def test_outlook_reply_block_is_removed():
    text = ("Approved.\n\n________________________________\nFrom: Carol <carol@example.com>\n"
            "Sent: Monday, January 1, 2024 9:00 AM\nTo: Dan\nSubject: Budget\n\nPlease approve.")
    assert strip_quoted(text)[0] == "Approved."


def test_inline_replies_keep_the_new_text():
    text = "> Can you come?\nYes\n> What time?\nNoon"
    assert strip_quoted(text)[0] == "Yes\nNoon"


def test_bare_forward_is_kept():
    text = "> only quoted text"
    assert strip_quoted(text) == ("> only quoted text", False)


def test_standard_delimiter_and_device_footer():
    assert strip_signature("Hi\n\nThanks\n-- \nBob Smith\nACME", "", None) == ("Hi\n\nThanks", "-- \nBob Smith\nACME")
    assert strip_signature("On my way\n\nSent from my iPhone", "", None) == ("On my way", "Sent from my iPhone")


def test_learned_signature_needs_repetition():
    stats = SignatureStats()
    signature = "Jane Doe\nSenior Analyst | Contoso\n+1 555 0100"
    bodies = ["Report attached.", "See you at 3.", "Can you review this?", "Done, thanks."]
    for b in bodies[:2]:
        stats.observe("jane@example.com", f"{b}\n\n{signature}")
    # Only two messages seen: not enough evidence yet.
    assert strip_signature(f"New note\n\n{signature}", "jane@example.com", stats)[1] == ""
    for b in bodies[2:]:
        stats.observe("jane@example.com", f"{b}\n\n{signature}")
    text, sig = strip_signature(f"New note\n\n{signature}", "jane@example.com", stats)
    assert text == "New note"
    assert sig == signature


def test_signature_never_removes_whole_body():
    stats = SignatureStats()
    for _ in range(5):
        stats.observe("x@example.com", "ok")
    assert strip_signature("ok", "x@example.com", stats) == ("ok", "")


def test_html_to_text_keeps_structure_and_marks_blockquotes():
    html = ("<html><head><style>p{}</style></head><body><p>Hello&nbsp;there</p>"
            "<ul><li>One</li><li>Two</li></ul><blockquote>old text</blockquote></body></html>")
    text = html_to_text(html)
    assert "Hello\xa0there" in text or "Hello there" in text
    assert "- One" in text and "- Two" in text
    assert "> old text" in text
    assert "p{}" not in text


GMAIL_FORWARD = ("FYI, see below.\n\n-- \nAnn\n\n---------- Forwarded message ---------\n"
                 "From: Carol <c@example.com>\nDate: Mon, Jan 1, 2024 at 9:00 AM\nSubject: Trip\nTo: Ann <a@example.com>\n\n"
                 "The flight leaves at 9am.\n\nOn Sun, Dec 31, 2023 at 8:00 PM Bob <b@example.com> wrote:\n> Which flight?")


def test_forwarded_message_is_kept_after_the_senders_own_text():
    result = clean_message(GMAIL_FORWARD, None, "a@example.com", None, subject="Fwd: Trip")
    assert result.text.startswith("FYI, see below.\n\n---------- Forwarded message ---------\nFrom: Carol")
    assert "The flight leaves at 9am." in result.text
    assert "Which flight?" in result.text           # the forwarded conversation is kept as sent
    assert result.signature == "--\nAnn"            # the forwarder's signature still goes


def test_forward_markers_count_without_a_forward_subject():
    text = "Look at this\n\nBegin forwarded message:\n\nFrom: Carol <c@example.com>\nSubject: Trip\n\nFlight at 9."
    assert "Flight at 9." in clean_message(text, None, "", None, subject="Trip").text


def test_outlook_and_yahoo_forwards_need_the_forward_subject():
    outlook = ("See below\n\n________________________________\nFrom: Carol <c@example.com>\n"
               "Sent: Monday, January 1, 2024 9:00 AM\nTo: Dan\nSubject: Budget\n\nPlease approve.")
    assert "Please approve." in clean_message(outlook, None, "", None, subject="FW: Budget").text
    assert clean_message(outlook, None, "", None, subject="Re: Budget").text == "See below"
    yahoo = "--- On Mon, 9/19/11, Judy <j@example.com> wrote:\n\n> Ingredients: butter\n> sugar"
    text = clean_message(yahoo, None, "", None, subject="Fw: Easy Lemon Bars").text
    assert "Ingredients: butter\nsugar" in text


def test_a_reply_that_quotes_a_forward_still_drops_the_quote():
    text = ("Thanks!\n\nOn Mon, Jan 1, 2024 at 10:00 AM Ann <a@example.com> wrote:\n"
            "> ---------- Forwarded message ---------\n> From: Carol\n> Flight at 9.")
    assert clean_message(text, None, "", None, subject="Re: Fwd: Trip").text == "Thanks!"


def test_clean_message_uses_html_when_no_plain_text():
    result = clean_message(None, "<div>Main point</div><blockquote>quoted</blockquote>", "", None)
    assert result.text == "Main point"
    assert result.quoted_removed
