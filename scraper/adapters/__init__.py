"""Adapter registry: adapter name (venues.yaml `adapter` field) -> module.

Each adapter module exposes scrape(venue, session, scraped_at) -> list[dict].
Adapters are written per ticketing platform, not per venue.
"""

from adapters import (alamo, docfilms_custom, drupal_calendar, eventive, filmbot, filmbot_graphql,
                      filmscene_agile, filmstreams_blackbaud, headless_agile,
                      heights_drupal, indy_systems,
                      musicbox_custom, trylon_wordpress, veezi,
                      wordpress_elevent)

ADAPTERS = {
    "wordpress_elevent": wordpress_elevent,
    "musicbox_custom": musicbox_custom,
    "eventive": eventive,
    "filmbot": filmbot,
    "filmbot_graphql": filmbot_graphql,
    "trylon_wordpress": trylon_wordpress,
    "drupal_calendar": drupal_calendar,
    "filmscene_agile": filmscene_agile,
    "filmstreams_blackbaud": filmstreams_blackbaud,
    "headless_agile": headless_agile,
    "veezi": veezi,
    "heights_drupal": heights_drupal,
    "docfilms_custom": docfilms_custom,
    "indy_systems": indy_systems,
    "alamo": alamo,
}
