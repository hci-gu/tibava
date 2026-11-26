import asyncio
import logging
from ray import serve
from typing import Dict
from ray.serve import Application

from tibava_data import DataManager
from inference_ray.plugin import AnalyserPluginManager, AnalyserPlugin


@serve.deployment
class Deployment:
    def __init__(self, plugin: AnalyserPlugin, data_manager: DataManager) -> None:
        self.plugin = plugin
        self.data_manager = data_manager
        self._inference_lock = asyncio.Lock()
        preload = getattr(self.plugin, "preload", None)
        if preload is not None:
            preload()

    async def __call__(self, request) -> Dict[str, str]:
        data = await request.json()
        # Blocking model/decoder work must not starve Ray's health checks and
        # autoscaling metrics. Keep one inference at a time per model replica.
        async with self._inference_lock:
            task = asyncio.create_task(asyncio.to_thread(self._run_inference, data))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # Cancelling an HTTP request cannot stop its worker thread.
                # Retain the lock until it finishes before reusing the model.
                try:
                    await task
                finally:
                    raise

    def _run_inference(self, data) -> Dict[str, str]:
        inputs = data.get("inputs")
        parameters = data.get("parameters")
        logging.info("###############")
        logging.info(inputs)
        logging.info(parameters)
        logging.info("###############")

        plugin_inputs = {}
        for name, id in inputs.items():
            data = self.data_manager.load(id)
            plugin_inputs[name] = data

        results = self.plugin(
            plugin_inputs, data_manager=self.data_manager, parameters=parameters
        )

        return {x: y.id for x, y in results.items()}


def app_builder(args) -> Application:
    logging.warning(args)
    data_manager = DataManager(args.get("data_path"))
    manager = AnalyserPluginManager()
    plugin = manager.build_plugin(args.get("model"), args.get("params", {}))

    return Deployment.bind(plugin, data_manager)
