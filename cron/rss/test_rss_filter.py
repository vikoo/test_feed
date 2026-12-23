import sys
import types
import unittest

# Stub optional runtime deps (feedparser / cron.strapi_api.apis) if absent in minimal test envs
if "cron.strapi_api.apis" not in sys.modules:
    apis_stub = types.ModuleType("cron.strapi_api.apis")
    apis_stub.f1_graphql_token = "stub_token"
    apis_stub.moto_graphql_token = "stub_token"
    sys.modules["cron.strapi_api.apis"] = apis_stub

from cron.rss.rss import should_include_feed


class TestGponeMotoGPFilter(unittest.TestCase):
    def test_keeps_gpone_motogp_articles(self):
        feed = {"link": "https://www.gpone.com/en/2026/12/22/motogp/carlo-pernats-report-card.html"}
        self.assertTrue(should_include_feed(False, feed, "gpone"))

    def test_drops_gpone_off_topic_categories(self):
        off_topic = [
            "https://www.gpone.com/en/2026/12/22/moto-news/wunderlich-two-insulated-bags.html",
            "https://www.gpone.com/en/2026/12/22/civ/civ-minimoto-introduces.html",
            "https://www.gpone.com/en/2026/12/22/wsbk/superbike-regulations.html",
            "https://www.gpone.com/en/2026/12/22/motoamerica/bautista-petrucci.html",
            "https://www.gpone.com/en/2026/12/18/dakar/ricky-brabec.html",
            "https://www.gpone.com/en/2026/12/19/moto-test/moto-morini-alltrhike.html",
            "https://www.gpone.com/en/2026/12/18/moto2/luca-lunetta.html",
            "https://www.gpone.com/en/2026/12/21/moto3/paolo-simoncelli.html",
            "https://www.gpone.com/en/blog/paolo-scalera/2026/12/21/intercontinental-games.html",
            "https://www.gpone.com/en/2026/12/18/news/harley-davidson-bagger.html",
            "",
        ]
        for link in off_topic:
            with self.subTest(link=link):
                self.assertFalse(should_include_feed(False, {"link": link}, "gpone"))

    def test_does_not_filter_other_sources_or_f1(self):
        self.assertTrue(should_include_feed(False, {"link": "https://motorsport.com/anything"}, "motorsport"))
        self.assertTrue(should_include_feed(False, {"link": "https://flipboard.com/topic/motogp"}, "flipboard"))
        self.assertTrue(should_include_feed(True, {"link": "https://www.gpone.com/en/2026/12/22/wsbk/x.html"}, "gpone"))

    def test_supports_feedparser_attribute_access(self):
        class Entry:
            link = "https://www.gpone.com/en/2026/12/22/motogp/valera-martin.html"

        self.assertTrue(should_include_feed(False, Entry(), "gpone"))


if __name__ == "__main__":
    unittest.main()
