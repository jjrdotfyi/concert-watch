# Concert watch

Emails you every Wednesday morning with concerts announced in the past week, in and around Indianapolis.

## What it checks

1. **Songkick** city pages: Indianapolis, Fort Wayne, Cincinnati, Columbus, Louisville, St. Louis, Chicago and Detroit. These cover small rooms as well as big venues, whoever sells the tickets. No key needed. The script reads the public pages, so it can break if Songkick changes its layout or blocks GitHub's servers.
2. **SeatGeek** (Platform API) and, when you have a key, **Ticketmaster** (Discovery API): every upcoming music event within 260 straight-line miles of downtown Indianapolis, 12 months out.
3. A show listed on more than one source is merged into one line.
4. `shows.json` keeps every show already seen. Only shows that are new since the last run get emailed.

260 straight-line miles reaches the Detroit suburbs (Pine Knob is about 251). Roads run longer than straight lines, so this is roughly a 4.5 to 5 hour drive. It also reaches Milwaukee, Nashville, Grand Rapids and Lexington.

## What gets emailed

1. **Artists you play.** Any show by a name in `watchlist.txt`, anywhere in the radius, whatever its genre tag. The list starts with about 205 artists from your NewPipe Wrapped.
2. **Indianapolis area.** Every new show within 35 miles of downtown. That covers the donut counties (Noblesville and Ruoff are about 15 to 25 miles out).
3. **Regional.** Shows farther out, only when their genre tag matches `regional_genre_keywords` in `config.json`. Grouped by the nearest of Fort Wayne, Cincinnati, Columbus, Louisville, St. Louis, Chicago and Detroit, then "Other cities."

Rows show date, time, venue, distance, genre, lowest listed price, and an amber "On sale" badge when tickets are not on sale yet.

## Changing the rules

All in `config.json`. Edit on GitHub with the pencil icon.

1. `metro_miles`: size of the Indy area. Default 35.
2. `max_miles`: outer radius. Default 260.
3. `regional_genre_keywords`: genre words that pass the regional filter. Current list leans on your Wrapped split: indie and alternative (46% of plays), hip-hop (45%), electronic (5%), plus rock, punk and R&B. Delete "rock" first if the regional list runs long.
4. `regional_include_untagged`: `true` also sends regional shows with no genre tag. Expect a lot more.
5. `skip_title_keywords`: shows whose title contains any of these are never sent (parking passes, VIP add-ons, tribute bands).
6. `hubs`: the cities used to group regional shows.
7. `songkick_metros`: the Songkick city pages to read. Each is the part of the page address after `/metro-areas/`, for example `25521-us-indianapolis`.

`watchlist.txt`: one artist per line. Put other names for the same act on the same line with `|`, for example `Kanye West | Ye`.

To preview with your current rules, go to **Actions > Send sample email > Run workflow**. It emails the first 40 current matches per section and does not touch the saved list.

## Setup (about 20 minutes)

1. **Get a SeatGeek client ID.** Sign in at seatgeek.com, go to seatgeek.com/account/develop, click **Create an app**, and copy the **Client ID** (and the secret, if shown).
2. **Optional: get a Ticketmaster key.** Sign up at developer.ticketmaster.com, open **My Apps**, and copy the **Consumer Key**. The script runs without it and skips Ticketmaster until the key is added. Ticketmaster-only shows then start alerting the week after the key goes in.
3. **Add secrets.** In the repository: **Settings > Secrets and variables > Actions > New repository secret**. Add:
   1. `SEATGEEK_CLIENT_ID`: the Client ID
   2. `SEATGEEK_SECRET`: the client secret (optional)
   3. `TICKETMASTER_KEY`: the Consumer Key, once you have one
   4. `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_TO`: same values as floor watch. You can reuse the same Gmail app password.
4. **Run it once by hand.** **Actions > Weekly concert check > Run workflow.** The first run saves every show already on sale and emails "baseline saved." That email lists the Indy-area venues found, so you can spot any missing venue.
5. **Optional:** run **Send sample email** to see what a full week looks like with your rules.

After that it runs on its own every Wednesday at about 7:23 am Eastern.

## Known gaps

1. A venue missing from Songkick and SeatGeek will not appear. Check the venue list in the first email and ask for a scraper for any venue that is missing.
2. If a Songkick city page returns nothing, the run saves that page to `debug/` and the email says so. That file shows what changed.
3. Genre tags come from the ticket sites and are often broad or missing. That is why the watchlist ignores genre.
4. An artist on the watchlist with a common name (for example "Venus" or "Divorce") can match a different act with the same name.

## If something goes wrong

1. A failed run emails "check needs attention" with the reason.
2. In the **Actions** tab, open the failed run, click the red step, and copy the log text.
3. "access refused" means an API key is wrong or expired.

## Notes

1. Each run commits an updated `shows.json`. Past shows are dropped from it automatically.
2. `tests/fixture_run.py` runs two fake weeks offline to check the merge and filter logic. `tests/songkick_check.py` checks the Songkick reader against a fake city page.
