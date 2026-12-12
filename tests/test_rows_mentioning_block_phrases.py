"""Rows that only MENTION a block phrase are real rows; a block page stored as a row stays fake (3.3.0).

Every row here has the shape of one found while grading real scrapers (the texts are made up): an ad whose text says
"members only", a job whose skill list says "scheduled maintenance", a review answer saying "pas disponibles", a job
snippet naming a "Sicherheitsüberprüfung", and a row the scraper itself declares an error. Each is judged through BOTH
paths (the measure.py reference and the engine). A row is fake when the block text IS its content, not when one text
field of an otherwise full row mentions the phrase; a declared error row is an error row, never a fake one."""
import unittest
from pathlib import Path

from scrapeoff import config, measure


def judge(fields: dict, rows: list[tuple[int, dict]], *, key: str, mapping: dict | None = None, n_inputs: int = 5):
    """(reference, engine) per-scraper measures for one scraper and one run over `rows` = [(input_index, row), ...]."""
    raw = {
        "config_version": 1,
        "bench": {"name": "t", "inputs": "in.txt", "mode": "list", "key": key, "repeats": 1, "repeat_delay_s": 0},
        "fields": fields,
        "scraper": [{"name": "s", "command": ["echo", "{inputs:file}"], "input_field": "inp", "map": mapping or {}}],
    }
    cfg = config.from_raw(raw, Path("/tmp/mention-rows.toml"), inputs=[config.Input(f"i{i}") for i in range(n_inputs)])
    runs = [{"scraper": "s", "repeat": 0, "status": "ok", "duration_s": 1.0, "row_count": len(rows)}]
    data = [{"run": 0, "scraper": "s", "repeat": 0, "input_index": i, "row": {**r, "inp": f"i{i}"}} for i, r in rows]
    ref = measure.measure_all(cfg, runs, data)["scrapers"]["s"]
    eng = measure.evaluate(cfg, {"runs": runs}, data)["scrapers"]["s"]
    return ref, eng


T = {"type": "text"}
TR = {"type": "text", "required": True}
U = {"type": "url"}
UR = {"type": "url", "required": True}

AD_FIELDS = {"adId": TR, "pageId": TR, "pageName": TR, "adUrl": U, "isActive": {"type": "bool"},
             "startDate": {"type": "date"}, "daysRunning": {"type": "number", "min": 0}, "body": T, "title": T,
             "linkUrl": U, "ctaText": T, "displayFormat": T}


def ad(i: int, **kw) -> dict:
    row = {"adId": f"90000000000000{i}", "adUrl": f"https://ads.example.com/library/?id=90000000000000{i}",
           "caption": "www.example-pizza.com", "cards": [], "country": "US", "ctaText": "Order now", "ctaType": "ORDER_NOW",
           "daysRunning": 3, "displayFormat": "VIDEO", "isActive": True, "linkDescription": None,
           "linkUrl": "https://www.example-pizza.com/", "pageId": "1000000001", "pageName": "Example Pizza",
           "publisherPlatforms": ["web", "app"], "query": "Example Pizza", "startDate": "2026-12-10", "title": None}
    row.update(kw)
    return row


JOB_FIELDS = {"id": TR, "title": TR, "company": TR, "url": UR, "description": T}
LONG_REAL = ("We are hiring a nurse for our clinic in Brooklyn. You will care for patients, keep records and work with a "
             "friendly team of doctors. Full benefits, paid time off and a pension plan are included from day one.")


class RowsThatMentionAPhrase(unittest.TestCase):
    def assert_clean(self, ref, eng, n):
        for name, m in (("measure.py", ref), ("engine", eng)):
            self.assertEqual(m["rows"]["fake"], 0, f"{name}: {m['fake_rows']['by_reason']}")
            self.assertEqual(m["rows"]["returned"], n, name)

    def test_ad_text_saying_members_only(self):
        body = ("Game night got WILD! Grabbed two large pies and unlocked the Golden Slice badge in the new Dungeon "
                "Quest season! Which reward are you picking first? Example Pizza Rewards members only. Ends 1/10/27. "
                "Game required and sold separately. See full terms at http://example-pizza.com/dungeon-quest/terms.\n"
                "(c) 2026 Example Games AB.")
        rows = [(1, ad(0, body=body))]
        # a short link description that is the phrase and nothing else, on six ads of one advertiser with a real body
        rows += [(2, ad(i, body="the best things in life are shared. especially when they come from our new menu",
                        pageName="Example Tacos", pageId="1000000002", linkDescription="Rewards Members only."))
                 for i in range(1, 7)]
        self.assert_clean(*judge(AD_FIELDS, rows, key="adId"), 7)

    def test_job_with_scheduled_maintenance_in_its_skill_list(self):
        row = {"jobKey": "a1b2c3d4e5f60718", "title": "Vehicle Service Technician", "company": "City of Exampleville",
               "url": "https://jobs.example.com/viewjob?jk=a1b2c3d4e5f60718", "city": "Exampleville",
               "attributes": ["Oil change", "Pressure gauges", "Corrective maintenance", "Automotive scheduled maintenance",
                              "Vision insurance"],
               "description": ("The Position\n\nThe purpose of this job is to do manual and mechanical work in the service "
                               "and maintenance of cars, trucks and other equipment of the city.\n\nDuties\n\nDoes routine "
                               "and preventive maintenance on vehicles and equipment, including oil changes, lubrication, "
                               "tire repair and battery testing.")}
        fields = {"jobKey": TR, "title": TR, "company": TR, "url": UR, "city": T, "description": T}
        self.assert_clean(*judge(fields, [(1, row)], key="jobKey"), 1)

    def test_review_whose_owner_answer_says_pas_disponibles(self):
        row = {"reviewId": 900000001, "rating": 2, "title": "Very disappointed", "language": "en", "tripType": "Family",
               "publishedDate": "2026-12-03", "visitDate": "2026-11", "authorName": "A reviewer", "authorLocation": "Belgium",
               "reviewUrl": "https://reviews.example.com/ShowUserReviews-r900000001-Park.html",
               "text": ("We were really let down by our day at the park, because several rides that we wanted to try "
                        "were closed.\n\nFirst of all, the big coaster, a ride we had dreamed of for a very long time, was "
                        "closed all day. Nobody told us before we paid for the tickets."),
               "ownerResponse": ("Bonjour,\n\nMerci d'avoir partagé votre retour d'expérience.\n\nNous sommes sincèrement "
                                 "désolés d'apprendre que plusieurs des attractions que vous souhaitiez découvrir "
                                 "n'étaient pas disponibles lors de votre visite. Nous comprenons tout à fait votre "
                                 "déception, en particulier lorsque certaines d'entre elles étaient fermées."),
               "ownerResponseBy": "Team_ExamplePark"}
        fields = {"reviewId": TR, "rating": {"type": "number", "min": 1, "max": 5, "required": True}, "title": T, "text": T,
                  "publishedDate": {"type": "date"}, "visitDate": T, "tripType": T, "authorName": T,
                  "authorLocation": T, "reviewUrl": U, "language": T}
        self.assert_clean(*judge(fields, [(1, row)], key="reviewId"), 1)

    def test_jobs_naming_a_sicherheitsueberpruefung(self):
        snippet_row = {
            "jobId": "90000001", "title": "Senior Software Developer 3D Deep Learning (m/w/d)",
            "companyName": "Beispiel Detection GmbH", "jobUrl": "https://jobs.example.de/stellenangebote--90000001-inline.html",
            "location": "Wiesbaden",
            "snippet": ("Jede Minute, jeden Tag trägt die Technologie von Beispiel Detection zur Bedrohungserkennung und "
                        "Sicherheitsüberprüfung dazu bei, Menschen und Infrastrukturen zu schützen und die Welt zu einem "
                        "sichereren Ort zu machen. Beispiel Detection ist ein weltweit tätiger Anbieter"),
            "benefits": ("- Vergütung nach Tarifvertrag je nach Qualifikation und Erfahrung\n- 39 Wochenstunden\n- Die "
                         "Möglichkeit 2 Tage pro Woche mobil zu arbeiten\n- 30 Tage Urlaub\n- Kostenlose Parkplätze auf "
                         "dem Werksgelände (nach Verfügbarkeit)")}
        benefits_row = {
            "jobId": "90000002", "title": "Kfz-Mechatroniker (m/w/d)", "companyName": "Beispiel Verkehrsbetriebe",
            "jobUrl": "https://jobs.example.de/stellenangebote--90000002-inline.html", "location": "Dortmund",
            "snippet": ("Wir sind ein modernes Verkehrsunternehmen mit rund 2.000 Beschäftigten und bringen jeden Tag "
                        "viele Menschen sicher an ihr Ziel. Für unsere Werkstatt suchen wir zum nächstmöglichen Zeitpunkt "
                        "eine engagierte Verstärkung für unser Team."),
            "benefits": ("- Attraktives, kollegiales und modernes Arbeitsumfeld\n- Betriebliche Weiterbildungen, z.B. für "
                         "die Durchführung der Abgasuntersuchungen und Sicherheitsüberprüfungen\n- Tarifliche Entlohnung "
                         "inklusive Zuschläge und Sonderzahlungen"),
            "benefitsList": ["Attraktives, kollegiales und modernes Arbeitsumfeld",
                             "Betriebliche Weiterbildungen, z.B. für die Durchführung der Abgasuntersuchungen und "
                             "Sicherheitsüberprüfungen"]}
        fields = {"jobId": TR, "title": TR, "company": TR, "url": UR, "location": T, "snippet": T}
        self.assert_clean(*judge(fields, [(1, snippet_row), (2, benefits_row)], key="jobId",
                                 mapping={"company": "companyName", "url": "jobUrl"}), 2)

    def test_declared_error_row_is_an_error_row(self):
        row = {"author": "A Maker", "channelName": "A Maker", "durationSeconds": 8,
               "error": "the video has no captions, and its audio cannot be downloaded for transcription",
               "errorCode": "NO_CAPTIONS", "platform": "video", "publishDate": "2026-12-11T21:58:02+00:00",
               "status": "error", "title": "My Genius Invention #maker #invention",
               "url": "https://video.example.com/shorts/AbCdEfGhIjK", "videoId": "AbCdEfGhIjK", "viewCount": 5915139}
        fields = {"videoId": TR, "url": UR, "text": TR, "title": TR, "durationSeconds": {"type": "number", "min": 1},
                  "author": T, "publishDate": {"type": "date"}, "viewCount": {"type": "number", "min": 0}}
        ref, eng = judge(fields, [(1, row)], key="videoId")
        self.assert_clean(ref, eng, 1)
        for name, m in (("measure.py", ref), ("engine", eng)):
            self.assertEqual(m["rows"]["error_rows"], 1, name)


class BlockPagesStayFake(unittest.TestCase):
    def assert_fake(self, rows):
        ref, eng = judge(JOB_FIELDS, rows, key="id")
        for name, m in (("measure.py", ref), ("engine", eng)):
            self.assertEqual(m["rows"]["fake"], len(rows), f"{name}: {m['fake_rows']['by_reason']}")
        self.assertEqual(ref["fake_rows"]["by_reason"], eng["fake_rows"]["by_reason"])

    def test_access_denied_page_with_long_reference_text(self):
        desc = ("Access Denied\n\nYou don't have permission to access \"http://www.example-shop.com/p/1\" on this "
                "server.\n\nReference #18.2f1e3b17.1765560000.5a3c9e1\n"
                "https://errors.example-cdn.net/18.2f1e3b17.1765560000.5a3c9e1 ") * 2
        self.assert_fake([(1, {"id": "k1", "title": "Access Denied", "company": "Example Shop",
                               "url": "https://www.example-shop.com/p/1", "description": desc})])

    def test_block_page_in_the_description_of_a_full_row(self):
        desc = ("Attention Required! | Cloudflare\nSorry, you have been blocked\nYou are unable to access "
                "example-jobs.com\nWhy have I been blocked?\nThis website is using a security service to protect itself "
                "from online attacks. The action you just performed triggered the security solution. There are several "
                "actions that could trigger this block including submitting a certain word or phrase, a SQL command or "
                "malformed data.\nCloudflare Ray ID: 8f2a1c3d4e5b6a7c - Performance & security by Cloudflare")
        self.assert_fake([(1, {"id": "k2", "title": "Senior Nurse", "company": "Mercy Hospital",
                               "url": "https://example-jobs.com/job/2", "description": desc})])

    def test_block_page_as_title_next_to_a_long_real_text(self):
        self.assert_fake([(1, {"id": "k3", "title": "Access to this page has been denied", "company": "Mercy Hospital",
                               "url": "https://example-jobs.com/job/3", "description": LONG_REAL})])


if __name__ == "__main__":
    unittest.main()
