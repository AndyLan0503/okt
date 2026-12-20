# The status pages: every public status page, and the service it reports on.
#
# To add a page, add an entry and open a PR. The key is the page's address,
# status.example.test/<key>, which stays once announced.
#
#   shop = {
#     heading  = "Shop"
#     service  = "globex/shop"
#     probe    = { url = "https://shop.example.test/healthz", every = 5 }
#   }
#
# Optional: regions (default ["north"]).
status_pages = {}
