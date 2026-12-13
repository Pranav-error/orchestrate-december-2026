"""Run the evaluator on the submitted output.csv: python3 code/evaluation/main.py [--sample]"""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).with_name("evaluate_plans.py")), run_name="__main__")
