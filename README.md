# fjordaan.net

Personal homepage of Francois Jordaan, served by GitHub Pages at https://fjordaan.net.

A plain static site: no build step, no JavaScript.

- `index.html`: the page
- `css/style.css`: styles (mobile-first, one breakpoint at 50em)
- `images/`: portrait (`francois.jpg`, `francois-760.jpg`) and social share image (`og-image.jpg`)
- `cv/`: CV and portfolio download page (PDFs hosted on Dropbox); `portfolio/` redirects to it
- `twitter/`: static archive of the @fjordaan Twitter account, one page per year (generated, don't edit by hand)
- `tools/build_twitter.py`: builds `twitter/` from an official Twitter/X archive zip
- `CNAME`: custom domain for GitHub Pages
- `.nojekyll`: serve files as-is, without Jekyll processing

Preview locally with `python3 -m http.server` and open http://localhost:8000.

## Rebuilding the Twitter archive

Needs `cwebp` (`brew install webp`). Point the script at the archive zip:

```
python3 tools/build_twitter.py ~/path/to/twitter-YYYY-MM-DD-....zip
```

It reads only the tweets, profile and media from the zip and ignores the rest (DMs, IP logs and so on). Media already in `twitter/media/` is not converted again.

Social icons are from [Simple Icons](https://simpleicons.org) (CC0).
