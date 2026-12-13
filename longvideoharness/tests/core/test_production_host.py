import unittest
from unittest.mock import Mock

from longvideoharness.adapters.production import ProductionHost, configure_host
from longvideoharness.diagnostics.diagnosis.provider import judge_object


class ProductionHostTest(unittest.TestCase):
    def test_judge_delegates_to_the_configured_host(self):
        host = Mock(spec=ProductionHost)
        host.judge.return_value = {"status": "ok"}
        configure_host(host)
        self.addCleanup(configure_host, None)
        self.assertEqual(judge_object("inspect", ["frame.jpg"]), {"status": "ok"})
        host.judge.assert_called_once_with("inspect", ["frame.jpg"], json_object=True)
