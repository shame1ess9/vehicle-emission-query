"""验证码识别与配置的单元测试：不发真实网络请求。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import captcha_solver
from captcha_config import CaptchaConfig, CaptchaConfigError, load_config


class CaptchaConfigTests(unittest.TestCase):
    def test_defaults_without_file(self) -> None:
        config = load_config(Path(tempfile.gettempdir()) / "不存在-captcha_config.json")
        self.assertEqual(config.samples, 3)
        self.assertEqual(config.max_attempts, 5)
        self.assertTrue(config.endpoint.startswith("https://"))

    def test_file_overrides_known_keys_and_ignores_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "captcha_config.json"
            path.write_text('{"samples": 1, "parallel_samples": false, "未必认识的键": 1}',
                            encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.samples, 1)
            self.assertFalse(config.parallel_samples)
            self.assertEqual(config.max_attempts, 5)

    def test_invalid_values_raise_readable_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "captcha_config.json"
            for payload in ('{"samples": 0}', '{"max_attempts": 99}',
                            '{"endpoint": "http://example.invalid/x"}', '{not json}',
                            '{"prompt": "weird"}'):
                with self.subTest(payload=payload):
                    path.write_text(payload, encoding="utf-8")
                    with self.assertRaises(CaptchaConfigError):
                        load_config(path)


class CaptchaSolverTests(unittest.TestCase):
    def test_compute_answer_handles_operators(self) -> None:
        self.assertEqual(captcha_solver.compute_answer("7×0"), "0")
        self.assertEqual(captcha_solver.compute_answer("3-9"), "-6")
        self.assertEqual(captcha_solver.compute_answer("2+2"), "4")
        self.assertEqual(captcha_solver.compute_answer("9×3"), "27")

    def test_majority_vote_and_self_computation(self) -> None:
        replies = iter(["<think>x</think>\n结果: 3+5=8", "结果: 3-5=-2", "结果: 3+5=8"])
        with patch("captcha_solver._chat", side_effect=lambda *a, **k: next(replies)):
            answer = captcha_solver.solve_captcha(b"img", CaptchaConfig(samples=3, parallel_samples=False))
        self.assertEqual(answer, "8")  # 多数是 3+5；即使模型算错，答案也由程序计算

    def test_model_answer_is_not_trusted(self) -> None:
        with patch("captcha_solver._chat", return_value="结果: 3+5=999"):
            answer = captcha_solver.solve_captcha(b"img", CaptchaConfig(samples=1, parallel_samples=False))
        self.assertEqual(answer, "8")

    def test_unparseable_replies_raise(self) -> None:
        with patch("captcha_solver._chat", return_value="看不清"):
            with self.assertRaises(captcha_solver.CaptchaError):
                captcha_solver.solve_captcha(b"img", CaptchaConfig(samples=2, parallel_samples=False))

    def test_chinese_operator_in_result_line_is_accepted(self) -> None:
        with patch("captcha_solver._chat", return_value="结果: 9乘6=54"):
            answer = captcha_solver.solve_captcha(b"img", CaptchaConfig(samples=1, parallel_samples=False))
        self.assertEqual(answer, "54")

    def test_prompt_style_selects_prompt(self) -> None:
        seen = []

        def fake(img, config, temperature, prompt):
            seen.append(prompt)
            return "结果: 3+5=8"

        with patch("captcha_solver._chat", side_effect=fake):
            captcha_solver.solve_captcha(b"img", CaptchaConfig(samples=1, parallel_samples=False))
            captcha_solver.solve_captcha(b"img", CaptchaConfig(samples=1, parallel_samples=False, prompt="long"))
        self.assertIs(seen[0], captcha_solver.SHORT_PROMPT)
        self.assertIs(seen[1], captcha_solver.QWEN_PROMPT)


if __name__ == "__main__":
    unittest.main()
