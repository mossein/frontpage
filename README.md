# front page!

wysiwyg copy editing for plain static sites, like it's 1998. browse your site,
click any text, delete, retype — same font, same layout — and it saves straight
back into your html source. microsoft frontpage energy, except it's one python
file and your markup stays exactly as you wrote it.

![demo](demo.gif)

## use

drop `frontpage.py` anywhere (or copy it into your site repo), then:

```sh
cd my-site
python3 frontpage.py
```

it serves the folder at `http://localhost:7777`, opens your browser, and puts a
**✎ edit** pill in the corner. click the pill, click any text, retype.

- click away or **cmd/ctrl+enter** → saves to the file (a toast tells you which one)
- **esc** → cancels the edit
- inline links and formatting survive — edit the sentence, the `<a>` tags stay

no dependencies, python 3.8+ stdlib only. `python3 frontpage.py --help` for
port/directory options.

## how it saves

not by rewriting your file. each save is a targeted find-and-replace of just the
fragment you changed plus a little surrounding context, so formatting is
preserved and `git diff` shows one-line changes.

browsers don't hand back html exactly as it's written on disk, so the matcher
normalizes both sides before comparing: line wraps inside tags (prettier loves
those), self-closing svg tags (`<path/>` vs `<path></path>`), and entity
references (`&amp;` vs `&`) all stop mattering. if a change still can't be
located unambiguously, it refuses to guess — you get a toast, the text stays
changed on screen, and the old/new markup is logged to the console. it never
mangles a file.

if the same copy exists on other pages too, the toast lists them.

## limitations

- only text that exists in an `.html` file can be saved — content injected by
  javascript at runtime can't be traced back to a source file
- `<title>` and meta descriptions live in `<head>`, which isn't clickable
- it's a local, single-person tool: it binds to `127.0.0.1` and has no auth.
  run it on your machine, review with `git diff`, deploy however you already do

## license

[mit](LICENSE)
