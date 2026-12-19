import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import preflight


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.plate = {'weight_g': '100', 'filament': 'PLA #FFFFFF'}
        self.spool = {'id': 3, 'type': 'PLA BASIC', 'color': 'FFFFFF',
                      'remaining_g': 250, 'name': 'Blueberry', 'price_rub': 990, 'net_g': 750}

    def test_sufficient_stock_and_cost_use_net_mass(self):
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('Хватит. После печати останется 150 г', text)
        self.assertIn('Пластик обойдётся в 132,00 ₽', text)
        self.assertNotIn('цвет', text.lower())

    def test_deficit_is_reported(self):
        self.spool['remaining_g'] = 80
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('Не хватит 20 г', text)
        self.assertIn('Пластик обойдётся', text)

    def test_unknown_zero_and_negative_stock_never_promises(self):
        for value in (None, 0, -10):
            self.spool['remaining_g'] = value
            text = preflight.describe(self.plate, self.spool)
            self.assertNotIn('Хватит', text)
            if value is None:
                self.assertIn('достаточность не подтверждена', text)
            else:
                self.assertIn('взвешиванием', text)

    def test_archived_or_missing_spool(self):
        self.assertIn('Катушка не выбрана', preflight.describe(self.plate, None))
        self.spool['archived_at'] = '2026-01-01'
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('недоступна', text)
        self.assertNotIn('Пластик обойдётся', text)

    def test_incompatible_material_blocks_stock_and_price_claims(self):
        self.plate['filament'] = 'PETG #FFFFFF'
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('Несовместимый материал', text)
        self.assertNotIn('Хватит', text)
        self.assertNotIn('Пластик обойдётся', text)

    def test_multiple_filaments_are_explicitly_uncertain(self):
        self.plate['filament'] = 'PLA #FFFFFF, PETG #ABCDEF'
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('несколько филаментов', text)
        self.assertNotIn('Пластик обойдётся', text)
        self.assertNotIn('Хватит', text)

    def test_unknown_weight_does_not_invent_cost_or_sufficiency(self):
        self.plate['weight_g'] = None
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('Вес задания неизвестен', text)
        self.assertNotIn('Пластик обойдётся', text)
        self.assertNotIn('Хватит', text)

    def test_unknown_price_has_compact_command_without_fake_numbers(self):
        self.spool.pop('price_rub')
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('/price 3 РУБЛИ ГРАММЫ', text)
        self.assertNotIn('990', text)

    def test_unknown_spool_material_does_not_claim_compatibility(self):
        self.spool.pop('type')
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('совместимость не подтверждена', text)
        self.assertNotIn('Хватит', text)

    def test_zero_price_is_a_known_zero_cost(self):
        self.spool['price_rub'] = 0
        text = preflight.describe(self.plate, self.spool)
        self.assertIn('Пластик обойдётся в 0,00 ₽', text)
        self.assertNotIn('/price', text)


if __name__ == '__main__':
    unittest.main()
