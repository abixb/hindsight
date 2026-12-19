# Hindsight

Look up a Hacker News username to get every comment in one place. Search them, see how they've changed, and download the lot.

It's one HTML page. There's no backend, no account, and no build step.

## Why it exists

The obvious way to get someone's HN comments is the Algolia search API. When I tried it on my own account, it returned **61 of my 272 comments**.

HN's official API has a complete list of everything a user has posted, so Hindsight asks for each item by its ID. That's slower, but it doesn't depend on a search index. If something can't be loaded, even after retries, Hindsight tells you, and the warning stays with your exports and the AI prompt.

## Use it

**In the browser:** open the page, type a username, and press **Look up**. If it's taking too long, you can stop and keep what's loaded.

**For thousands of comments,** run the script and drop its file onto the page:

```
python pull_hn.py USERNAME
```

It needs Python 3.8 or newer and nothing else. Usernames are case-sensitive.

An incomplete pull is saved under a different name, so it can't replace a complete one.

You get comments per year, the threads you replied in most, search across everything, and exports to JSON or Markdown. There's also a prompt you can paste into your own AI.

## The AI portrait

The prompt is meant to be small enough to paste into an ordinary AI chat, so Hindsight picks a sample of about 60,000 characters. If your AI can take more, attach the Markdown export instead. Every year gets a place, then the years take turns adding their longest remaining comment until the space runs out. That keeps one busy year from drowning out the others.

Copy the prompt and paste it into any AI you like. You can read the whole thing first. Hindsight never sends it anywhere itself.

Length is a rough stand-in for substance. It favors long comments, rants included, and can miss a great one-liner. HN doesn't publish comment scores, so picking by votes isn't possible.

The prompt tells the AI not to guess at anyone's health, religion, sexuality, finances, identity, or location. That's a request to the model, not a guarantee.

## Privacy and security

- Comments go from HN's API straight to your browser. This project has no server to send them to.
- A [content security policy](https://developer.mozilla.org/docs/Web/HTTP/CSP) allows only the page's own script to run, and only lets it connect to HN.
- Comment HTML goes through an allow-list, and imported files are treated as untrusted and rebuilt field by field.
- Fonts are bundled, so nothing loads from a third party.

You can read all of it with View Source.

## Being polite to HN

The page and the script make at most 12 requests at a time. They wait longer after each error, pause everything if HN asks for a break, and stop if HN stops responding. The example buttons on the page load at most 1,000 posts each, because some of those accounts are huge. HN's API is read-only, so nothing here can post or vote.

## Run your own copy

Put the files on any static host. For GitHub Pages: **Settings → Pages → Deploy from a branch → main → / (root)**.

If you edit the JavaScript in `index.html`, refresh its hash or the browser will refuse to run it:

```
python tools/update_csp.py
```

## Tests

```
pip install pytest playwright
playwright install chromium
pytest tests
```

They use made-up data, so they never contact HN.

## Known limits

- Deleted comments are gone from HN's API, so they can't be recovered.
- HN sometimes returns nothing for a post. Hindsight asks twice, then tells you how many.
- "Favorite hour" uses your time zone, not the commenter's.
- Years are counted in UTC.

## Credits

Idea and direction by [abixb](https://news.ycombinator.com/user?id=abixb). The code was written with Claude and reviewed with OpenAI's Codex. Fonts are Fraunces and JetBrains Mono, both under the SIL Open Font License (see `fonts/`).

Not affiliated with Hacker News or Y Combinator. [MIT license](LICENSE).
