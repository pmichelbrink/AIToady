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


def test_clean_message_uses_html_when_no_plain_text():
    result = clean_message(None, "<div>Main point</div><blockquote>quoted</blockquote>", "", None)
    assert result.text == "Main point"
    assert result.quoted_removed
