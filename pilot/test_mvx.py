import unittest
from mvx_snapshot import positions


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.pair = dict(id="LP", totalValue=10)
        self.page = [dict(address="erd1"+c*58, balance="50") for c in "ab"]
        self.data = {"tokens/LP":dict(identifier="LP", isPaused=False, initialMinted="10",
                                      minted="110", burnt="20"),
                     "tokens/LP/accounts/count":2,
                     "tokens/LP/accounts?from=0&size=100":self.page}

    def test_initial_supply(self):
        self.assertEqual([x[2] for x in positions(self.pair,self.data.get)], [5000000]*2)

    def test_incomplete(self):
        self.page.pop()
        self.assertRaises(ValueError,positions,self.pair,self.data.get)

    def test_duplicate(self):
        self.page[1] = self.page[0]
        self.assertRaises(ValueError,positions,self.pair,self.data.get)

    def test_mismatch(self):
        self.page[0]["balance"] = "51"
        self.assertRaises(ValueError,positions,self.pair,self.data.get)
