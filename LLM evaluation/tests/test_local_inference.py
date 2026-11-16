import argparse
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / "LLM workspace" / "local_inference"))
from run_local import require_cuda_devices, server_command


class ServerCommandTests(unittest.TestCase):
    def settings(self, accelerator: str, gpu_layers: int) -> argparse.Namespace:
        return argparse.Namespace(
            server_image="llama-server-test", model_memory="2g", model_cpus=2,
            context_size=4096, threads=2, accelerator=accelerator,
            gpu_devices="all", gpu_layers=gpu_layers,
        )

    def test_cpu_and_cuda_keep_the_model_on_the_private_network(self):
        checkpoint = Path("/models/checkpoint.gguf")
        cpu = server_command(self.settings("cpu", 0), "server", "private", checkpoint)
        cuda = server_command(self.settings("cuda", 99), "server", "private", checkpoint)
        for command in (cpu, cuda):
            self.assertEqual(command[command.index("--network") + 1], "private")
            self.assertNotIn("--publish", command)
            self.assertIn("readonly", command[command.index("--mount") + 1])
        self.assertNotIn("--gpus", cpu)
        self.assertEqual(cpu[cpu.index("--n-gpu-layers") + 1], "0")
        self.assertEqual(cuda[cuda.index("--gpus") + 1], "all")
        self.assertEqual(cuda[cuda.index("--n-gpu-layers") + 1], "99")

    def test_mock_model_uses_its_own_image_and_mounts_no_checkpoint(self):
        settings = self.settings("cpu", 0)
        settings.mock_model, settings.seed = True, 7
        command = server_command(settings, "server", "private", None)
        self.assertNotIn("--mount", command)
        self.assertNotIn("--publish", command)
        self.assertEqual(command[command.index("private") - 1], "--network")
        self.assertEqual(command[command.index("aardvark-mock-model:latest") + 1:][:2], ["--host", "0.0.0.0"])
        self.assertEqual(command[-1], "7")

    @patch("run_local.docker")
    def test_unavailable_gpu_fails_before_model_start(self, invoke_docker):
        invoke_docker.return_value = subprocess.CompletedProcess([], 1, "", "no adapters")
        with self.assertRaisesRegex(RuntimeError, "no adapters"):
            require_cuda_devices("all")
        self.assertEqual(invoke_docker.call_args.args[:5],
                         ("run", "--rm", "--gpus", "all", "--network"))


if __name__ == "__main__":
    unittest.main()
