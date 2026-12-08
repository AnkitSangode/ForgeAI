import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

scenario_dir = Path(__file__).resolve().parents[1]
solution_path = scenario_dir / "solution.py"
module_name = f"scenario_{scenario_dir.name.lower()}_solution"

spec = spec_from_file_location(module_name, solution_path)

if spec is None or spec.loader is None:
    raise ImportError(f"Cannot load scenario solution: {solution_path}")

solution_module = module_from_spec(spec)
sys.modules[module_name] = solution_module
spec.loader.exec_module(solution_module)
sys.modules["solution"] = solution_module
