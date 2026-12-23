"""Endpoint settings come from the environment: any OpenAI-compatible server, an optional
API token sent as a Bearer header, and sampling parameters sent only when set."""
import importlib
import os
import unittest


def fresh(env):
    keep = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items() if v is not None})
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
    try:
        from pdfua import run_vlm
        return importlib.reload(run_vlm)
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class VlmConfigTest(unittest.TestCase):
    def test_endpoint_model_and_token(self):
        m = fresh({"PDFUA_VLM_BASE_URL": "http://host:1234/v1/", "PDFUA_VLM_MODEL": "m",
                   "PDFUA_VLM_API_KEY": "t0k"})
        self.assertEqual(m.URL, "http://host:1234/v1/chat/completions")
        self.assertEqual(m.MODEL, "m")
        self.assertEqual(m.HDRS["Authorization"], "Bearer t0k")

    def test_no_token_no_header(self):
        m = fresh({"PDFUA_VLM_BASE_URL": "http://h/v1", "PDFUA_VLM_MODEL": "m", "PDFUA_VLM_API_KEY": None})
        self.assertNotIn("Authorization", m.HDRS)

    def test_sampling_only_when_set(self):
        m = fresh({"PDFUA_VLM_TEMPERATURE": None, "PDFUA_VLM_TOP_P": None, "PDFUA_VLM_SEED": None,
                   "PDFUA_VLM_EXTRA_BODY": None})
        self.assertEqual(m.sampling(), {})
        os.environ["PDFUA_VLM_TEMPERATURE"] = "0.2"
        os.environ["PDFUA_VLM_EXTRA_BODY"] = '{"top_k": 20}'
        try:
            self.assertEqual(m.sampling(), {"temperature": 0.2, "top_k": 20})
        finally:
            del os.environ["PDFUA_VLM_TEMPERATURE"], os.environ["PDFUA_VLM_EXTRA_BODY"]


if __name__ == "__main__":
    unittest.main()
