"""Pipeline and artifact manager"""

from __future__ import annotations

import importlib
import json
import logging
import os
import shutil
import sys
import threading
import time
import traceback
from datetime import datetime
from getpass import getuser
from pathlib import Path
from socket import gethostname
from typing import Any
from uuid import UUID, uuid4

import duckdb
import pandas as pd
from jinja2 import ChoiceLoader, DictLoader, Environment
from rich import get_console
from rich.logging import RichHandler

import curifactory
import curifactory.experimental as cf


class _ManagerContext(threading.local):
    def __init__(self):
        self._manager: Manager = None

    @property
    def manager(self):
        if self._manager is None:
            self._manager = Manager.default_manager()
        return self._manager


MANAGER_CONTEXT = _ManagerContext()

CONFIGURATION_FILE = "curifactory_config.json"
"""The expected configuration filename."""
TIMESTAMP_FORMAT = "%Y-%m-%d-T%H%M%S"
"""The datetime format string used for timestamps in pipeline run reference names."""


class Manager:
    def __init__(
        self,
        database_path: str = "data/store.db",
        cache_path: str = "data/cache",
        reports_path: str = "reports",
        logs_path: str = "logs",
        default_runs_path: str = "data/runs",
        default_pipeline_modules: list[str] = None,
        **additional_configuration,
    ):
        self._pipeline_defining_stack = []
        """Use this to capture context of stages etc."""

        self.pipelines = {}
        """dictionary of pipeline dataclasses keyed by dataclass name."""
        self.parameterized_pipelines = {}
        """Dictionary of initialized (parameterized) pipelines keyed by dataclass type"""
        self.pipeline_ref_names = {}
        """Dictionary of possible names/references to use to refer to specific pipelines."""
        self.advertised_pipeline_ref_names = {}
        """To simplify listing pipeline references, keep track of the "shortest" to resolve for each one."""
        self.advertised_pipeline_ref_names_full = {}
        """Track the module associated with the advertised name"""
        self.imported_module_names = []
        """List of module strings that have been successfully imported and parsed for pipelines."""
        self.failed_imports = {}
        """Dictionary of import module strings and tuples of the exceptions that were raised and tracebacks."""

        # ---- configuration ----
        self.database_path = database_path
        # self.run_table = "cf_run"  # TODO: not used yet

        self.cache_path = cache_path

        self.reports_path = reports_path

        self.logs_path = logs_path

        self.default_runs_path = default_runs_path

        self.repr_functions: dict[type, callable] = {
            duckdb.DuckDBPyRelation: lambda obj: f"(duckdb) {len(obj)} rows",
            pd.DataFrame: lambda obj: f"(pandas) {len(obj)} rows",
        }

        self.jinja_templates = {
            "default_index.html": """
            <html>
                <head>
                    <style>
                    {% include "common.css" %}
                    {% include "index_style.css" %}
                    </style>
                    <title>Reports Index</title>
                </head>
                <body>
                    <h1 id='title'>Pipeline Reports</h1>

                    <h2>Pipelines</h2>
                    <ul>
                        {% for key in sections %}
                            <li><a href='#{{ key }}'>{{ key }}</a></li>
                        {% endfor %}
                        <li><a href='#ALL'>All runs</a></li>
                    </ul>

                    {% for key, value in sections.items() %}
                        <a name='{{ key }}'></a>
                        <h2>{{ key }}</h2>
                        <ul>
                        {% for pipeline_run in value %}
                            <li>{% include "pipeline_run.html" %}</li>
                        {% endfor %}
                        </ul>
                    {% endfor %}

                    <a name='ALL'></a>
                    <h2>All runs</h2>
                    {% for pipeline_run in all_runs %}
                        {% include "pipeline_run.html" %}
                    {% endfor %}
                </body>
            </html>
            """,
            "common.css": """
                #title {
                    padding: 10px;
                    border-bottom: 1px solid black;
                }
                body {
                    font-family: Tahoma, sans-serif;
                }
                h2 {
                    border-bottom: 1px solid silver;
                    padding: 5px;
                }
            """,
            "index_style.css": """
                .run_color_block_success {
                    background-color: green;
                }
                .run_color_block_error {
                    background-color: red;
                }
                .error_text {
                    color: red;
                }
            """,
            "pipeline_run.html": """
                <p>
                {% if pipeline_run['succeeded'] %}
                    <span class='run_color_block_success'>
                {% elif not pipeline_run['succeeded'] %}
                    <span class='run_color_block_error'>
                {% endif %}
                &nbsp;&nbsp;</span>

                <a href='{{ pipeline_run['reference'] }}/{{ pipeline_run['reference'] }}.html'>{{ pipeline_run['reference'] }}</a> ({{ pipeline_run['pipeline_name'] }}) [{{ pipeline_run['user'] }}@{{ pipeline_run['hostname'] }}]

                {% if not pipeline_run['succeeded'] %}
                    <span class='error_text'>{{ pipeline_run['exception'] }}</span>
                {% endif %}

                </p>
            """,
            "default_report.html": """
            <html>
                <head>
                    <title>{{ pipeline_name }}/{{ pipeline_run_num }}</title>
                    <style>
                    {% include "common.css" %}
                    {% include "report_style.css" %}
                    </style>
                </head>
                <body>
                    <h1 id='title'>{{ reference_name }}</h1>
                    <!-- <h3>Pipeline: {{ pipeline_name }} ({{ pipeline_class_name }})</h3> -->

                    {% include "metadata.html" %}

                    {% if pipeline_succeeded == False %}
                        <p class='error_msg'>{{ pipeline_exception }}</p>
                        <pre class='error_stack'>
{{ pipeline_exception_stack }}
                        </pre>
                    {% endif %}

                    {% if cli %}
                    <p class='cli_command'>Run command was: <pre>{{ cli }}</pre></p>
                    {% endif %}

                    <a name='top'></a>
                    <h2>Table of Contents</h2>
                    <ul id='toc'>
                        <li><a href='#reportables'>Reportables</a></li>
                        <li><a href='#map'>Map</a></li>
                        <li><a href='#params'>Parameters</a></li>
                        <li><a href='#env'>Environment</a></li>
                    </ul>

                    <a name='reportables'></a>
                    <h2>Reportables</h2>
                    <p><a href='#top'>back to top</a></p>
                    <ul id='reportables-list'>
                    {% for group in reportable_groups %}
                        <li>{{ group }}<ul>
                        {% for reportable in reportable_groups[group] %}
                            <li><a href='#{{ reportable.qualified_name }}'>{{ reportable.qualified_name }}</a></li>
                        {% endfor %}</ul></li>
                    {% endfor %}
                    {% for reportable in ungrouped_reportables %}
                        <li><a href='#{{ reportable.qualified_name }}'>{{ reportable.qualified_name }}</a></li>
                    {% endfor %}
                    </ul>

                    {% for group in reportable_groups %}
                        <h3 class='reportable-group-title'>{{ group }}</h3>
                        {% for reportable in reportable_groups[group] %}
                            {% include "reportable.html" %}
                        {% endfor %}</ul></li>
                    {% endfor %}

                    {% for reportable in ungrouped_reportables %}
                        {% include "reportable.html" %}
                    {% endfor %}

                    <a name='map'></a>
                    <h2>Pipeline map</h2>
                    <p><a href='#top'>back to top</a></p>
                    {{ map }}

                    <a name='params'></a>
                    <h2>Parameters</h2>
                    <p><a href='#top'>back to top</a></p>
                    <pre>
{{ parameters }}
                    </pre>

                    <a name='env'></a>
                    <h2>Environment</h2>
                    <p><a href='#top'>back to top</a></p>
                    <details>
                        <summary>Global configuration</summary>
                        {{ global_config }}
                    </details>
                    <details>
                        <summary>Host Environment</summary>
                        {{ host_env }}
                    </details>
                    <details>
                        <summary>Pip freeze</summary>
                        <pre>
{{ pip_env }}
                        </pre>
                    </details>
                    <details>
                        <summary>Conda environment</summary>
                        <pre>
{{ conda_env }}
                        </pre>
                    </details>
                </body>
            </html>
            """,
            "report_style.css": """
                .reportable {
                    border: 1px solid gray;
                    display: inline-block;
                    vertical-align: top;
                    padding: 5px;
                    padding-top: 0px;
                    padding-bottom: 0px;
                }
                .metadata_block {
                    border-left: 2px solid silver;
                    background-color: #E5E5E5;
                    display: inline-block;
                    padding: 20px;
                    padding-left: 30px;
                    padding-right: 30px;
                    margin: 0px;
                    font-family: monospace;
                    font-size: 12pt;
                }
                .error_stack {
                    border-left: 2px solid red;
                    background-color: #FFDDDD;
                    display: inline-block;
                    padding: 20px;
                    padding-left: 30px;
                    padding-right: 30px;
                    margin: 0px;
                }
                .error_msg {
                    color: red;
                }
            """,
            "reportable.html": """
                <div class='reportable'>
                    <a name='{{ reportable.qualified_name }}'></a>
                    <h3>{{ reportable.qualified_name }}</h3>
                    {{ reportable.html }}
                    <p><a href='#reportables'>back to reportables</a></p>
                </div> <!-- /reportable -->
            """,
            "metadata.html": """
                <div class='metadata_block'>
                    <table>
                    {% for key, value in pipeline_metadata.items() %}
                        <tr><td>{{ key }}: </td><td><b>{{ value }}</b></td></tr>
                    {% endfor %}
                    </table>
                    {% if prev_references|length > 0 %}
                        Based on previous runs:
                        <ul>
                        {% for item in prev_references %}
                            <li><a href='reports/{{ item }}/{{ item }}.html'>{{ item }}</a></li>
                        {% endfor %}
                        </ul>
                    {% endif %}
                </div>
            """,
            # "metadata.html": """
            #     <div class='metadata_block'>
            #         <ul>
            #         {% for key, value in pipeline_metadata.items() %}
            #             <li>{{ key }}: <b>{{ value }}</b></li>
            #         {% endfor %}
            #         </ul>
            #     </div>
            # """,
        }

        self.default_pipeline_modules: list[str] = default_pipeline_modules

        self.additional_configuration: dict[str, Any] = additional_configuration
        """Anything in additional configuration can be accessed/referenced in stages"""
        # ---- /configuration ----

        self.current_pipeline_run: cf.Pipeline = None
        self.current_pipeline_run_target: cf.Artifact = None
        self.current_stage: cf.Stage = None
        self.currently_recording: bool = False

        self.current_cli: str = None
        """Tracks what the command used to run this was, if pipeline spawned from CLI."""

        self.error_state: bool = False

        self.logging_initialized: bool = False
        self._logger = None

        self._sys_paths_added: bool = False
        self.project_root: str = cf.utils.find_root_dir(CONFIGURATION_FILE)

        self.jinja_environment = None

        self.debug_imports_mode: bool = False
        """Debug mode is set by the CLI to get additional info like timings of imports etc. (intended to help
        figure out how to speed up basic cf commands)"""

        self.ensure_sys_path()
        self.resolve_dir_paths()
        self.ensure_dir_paths()
        self.ensure_store_tables()

        with self.db_connection() as db:
            if cf.db_tables.get_schema_version(db) != cf.db_tables.SCHEMA_VERSION:
                # self.init_root_logging()
                import warnings

                warnings.warn(
                    "Curifactory store database is incorrect version, see `cf db version` and `cf db verify`"
                )
                self.logger.warning(
                    "Curifactory store database is incorrect version, see `cf db version` and `cf db verify`"
                )

        self._default_imports = False
        # self.load_default_pipeline_imports()

        # self.env_type = None
        # """Whether this manager is being run from CLI, a python script, etc."""

    @property
    def config(self) -> dict[str, Any]:
        return {
            "database_path": self.database_path,
            "cache_path": self.cache_path,
            "reports_path": self.reports_path,
            "logs_path": self.logs_path,
            "default_runs_path": self.default_runs_path,
            "default_pipeline_modules": self.default_pipeline_modules,
            **self.additional_configuration,
        }

    @property
    def runs(self) -> pd.DataFrame:
        with self.db_connection() as db:
            return db.sql("SELECT * FROM cf_run").df()

    def load_jinja_env(self):
        self.jinja_environment = Environment(
            loader=ChoiceLoader(
                [
                    DictLoader(self.jinja_templates)
                    # FileSystemLoader ...
                ]
            ),
            autoescape=False,
        )

    def get_pipeline(self, module_or_ref: str) -> cf.Pipeline:
        self.load_default_pipeline_imports()
        self.import_pipelines_from_module(module_or_ref)
        resolved = self.resolve_reference(module_or_ref)
        if "pipeline_instance" in resolved:
            return resolved["pipeline_instance"]
        elif "reference_instance" in resolved:
            return resolved["reference_instance"]
        print(module_or_ref, " not found")
        print("Found pipelines:")
        print(self.get_pipeline_names())

    def get_pipeline_names(self, module: str = None) -> list[str]:
        self.load_default_pipeline_imports()
        if module is not None:
            self.import_pipelines_from_module(module)
        return list(self.pipeline_ref_names.keys())

    def resolve_reference(self, ref_str: str, types: list[str] = None):
        # possible types:
        # * module
        # * module list?
        # * pipeline class
        # * pipeline class list
        # * pipeline instance
        # * pipeline instance list
        # * mixed pipeline class/instance list?
        # * artifact
        # * artifact list
        # * stage
        # * cacher_path --> artifact
        # * pipeline reference name (db)

        resolutions = {}
        # TODO: have an "exact_match" key which is a list of the other keys in
        # which there is an exact (and not just partial/filter) match

        # TODO: check for path (if contains '/'?)

        if (
            types is None
            or "module" in types
            or "pipeline" in types
            or "pipeline_instance" in types
            or "pipeline_instance_list" in types
            or "pipeline_class" in types
            or "pipeline_class_list" in types
        ):
            reference_parts = self.divide_reference_parts(ref_str)
            # print("ref parts", reference_parts)
            if reference_parts["module"] is not None:
                if "module" not in resolutions:
                    resolutions["module"] = []
                resolutions["module"].append(reference_parts["module"])

            if reference_parts["pipeline"] is not None:
                if reference_parts["pipeline"] in self.pipeline_ref_names:
                    resolutions["pipeline_instance"] = self.pipeline_ref_names[
                        reference_parts["pipeline"]
                    ]
                if reference_parts["pipeline"] in self.pipelines:
                    resolutions["pipeline_class"] = self.pipelines[
                        reference_parts["pipeline"]
                    ]

                resolutions["pipeline_instance_list"] = {
                    name: self.pipeline_ref_names[name]
                    for name in self.pipeline_ref_names.keys()
                    if name.startswith(reference_parts["pipeline"])
                }
                # TODO: class list should also be based on module if pipeline is ""
                resolutions["pipeline_class_list"] = [
                    self.pipelines[name]
                    for name in self.pipelines.keys()
                    if name.startswith(reference_parts["pipeline"])
                ]

            if "pipeline_instance" in resolutions:
                # check for artifacts
                if reference_parts["artifact_filter"] is not None:
                    resolutions["artifact_list"] = resolutions[
                        "pipeline_instance"
                    ].artifacts.filter(reference_parts["artifact_filter"])
                    if len(resolutions["artifact_list"]) == 1:
                        resolutions["artifact"] = resolutions["artifact_list"][0]

        if types is None or "runs" in types:
            with self.db_connection() as db:
                # TODO: prob shouldn't be checking reference itself??
                ref_name_str = ref_str
                if "." in ref_name_str:
                    ref_name_str = ref_str[: ref_str.index(".")]
                references_df = db.sql(
                    f"SELECT * FROM cf_run WHERE starts_with(reference, '{ref_name_str}')"
                ).df()

            resolutions["reference_names"] = references_df.reference.values.tolist()
            if len(resolutions["reference_names"]) == 1:
                resolutions["reference_instance"] = cf.PipelineFromRef(
                    resolutions["reference_names"][0]
                )

            if (
                "pipeline_instance" not in resolutions
                and "reference_instance" in resolutions
            ):
                # if reference_parts["artifact_filter"] is not None:
                if "." in ref_str:
                    filter_str = ref_str[ref_str.index(".") + 1 :]
                    resolutions["artifact_list"] = resolutions[
                        "reference_instance"
                    ].artifacts.filter(filter_str)
                    if len(resolutions["artifact_list"]) == 1:
                        resolutions["artifact"] = resolutions["artifact_list"][0]

            # resolutions["pipeline_instance_list"] = [
            #     self.pipeline_ref_names[name] for name in
            #     self.pipeline_keys_matching(reference_parts["pipeline"])
            # ]
        # if reference_parts["artifact_filter"] is not None:
        #
        #     if "artifact" not in resolutions:

        return resolutions

    def pipeline_keys_matching(self, prefix: str) -> list[str]:
        found = []
        for key in self.pipeline_ref_names.keys():
            if key.startswith(prefix):
                found.append(key)
        return found

    def load_default_pipeline_imports(self):
        if self._default_imports:
            return
        if self.default_pipeline_modules is not None:
            # import_times = {}
            for module in self.default_pipeline_modules:
                # start = time.perf_counter()
                self.import_pipelines_from_module(module)
                # end = time.perf_counter()
                # import_times[module] = end - start
            # self.logger.debug("------ Default pipeline import times ------")
            # for key, value in import_times.items():
            #     self.logger.debug(f"{key} - {cf.utils.human_readable_time(value)}")

        self._default_imports = True

    def import_pipelines_from_module(self, module_str: str) -> str:
        # try to load the module
        self.logger.debug(f"Attempting to import {module_str}")
        try:
            module = self.quietly_import_module(module_str)
        except Exception as e:
            self.failed_imports[module_str] = (e, traceback.format_exc())
            return ""
        remainder = None
        while module is None:
            if remainder is None:
                remainder = module_str.split(".")[-1]
            else:
                remainder = module_str.split(".")[-1] + f".{remainder}"

            if "." not in module_str:
                # TODO: error? or no?
                return remainder
            # keep going "up" a . to try to find a valid module
            module_str = ".".join(module_str.split(".")[:-1])
            try:
                module = self.quietly_import_module(module_str)
            except Exception as e:
                self.failed_imports[module_str] = (e, traceback.format_exc())
                return ""

        self.imported_module_names.append(module_str)

        # parse through all the things in the module looking for pipelines and
        # pipeline classes
        for attr in dir(module):
            value = getattr(module, attr)
            if isinstance(value, cf.Pipeline):
                self.add_pipeline_to_ref_names(module_str, attr, value)
            # check for pipeline types
            elif type(value).__name__ == "PipelineFactoryWrapper":
                # check if making a default is possible
                can_make_default = True
                for field in value.field_tuples:
                    if not isinstance(field, tuple) or len(field) < 3:
                        # no default specified
                        can_make_default = False
                if can_make_default:
                    pipeline = value(f"{value.type_name}_default")
                    # self.add_pipeline_to_ref_names(
                    #     module_str, value.type_name, pipeline
                    # )
                    # NOTE: using value.type_name can sometimes
                    # cause unnecessary conflicts
                    self.add_pipeline_to_ref_names(
                        module_str, f"{value.type_name}_default", pipeline
                    )

        # return the piece of the module_str that wasn't the module
        return remainder

    def add_pipeline_to_ref_names(
        self, module_str: str, attr_name: str, pipeline: cf.Pipeline
    ):
        """Add the pipeline to the ref names dictionary under all logical names."""
        # NOTE: pass None for attr name for things like from list, and then only
        # the name gets added
        module_pieces = module_str.split(".")

        # TODO: handle if name already exists
        for i in range(len(module_pieces) + 1):
            # the smallest case (just the pipeline/attr name)
            if i == 0:
                if attr_name is not None:
                    # check that it doesn't already exist
                    if (
                        attr_name in self.pipeline_ref_names
                        and pipeline != self.pipeline_ref_names[attr_name]
                    ):
                        # CONFLICT, don't add and remove existing to avoid
                        # ambiguity
                        del self.pipeline_ref_names[attr_name]
                        if attr_name in self.advertised_pipeline_ref_names:
                            del self.advertised_pipeline_ref_names[attr_name]
                            del self.advertised_pipeline_ref_names_full[attr_name]
                    else:
                        self.pipeline_ref_names[attr_name] = pipeline
                # check for name conflict
                if (
                    pipeline.name in self.pipeline_ref_names
                    and pipeline != self.pipeline_ref_names[pipeline.name]
                ):
                    # CONFLICT
                    del self.pipeline_ref_names[pipeline.name]
                    if pipeline.name in self.advertised_pipeline_ref_names:
                        del self.advertised_pipeline_ref_names[pipeline.name]
                        del self.advertised_pipeline_ref_names_full[pipeline.name]
                else:
                    self.pipeline_ref_names[pipeline.name] = pipeline
                    self.advertised_pipeline_ref_names[pipeline.name] = pipeline
                    self.advertised_pipeline_ref_names_full[pipeline.name] = module_str
                continue

            # add refs for with progressively deeper module name attached
            building_module_str = ".".join(module_pieces[-i:])
            if attr_name is not None:
                self.pipeline_ref_names[f"{building_module_str}.{attr_name}"] = pipeline
            self.pipeline_ref_names[f"{building_module_str}.{pipeline.name}"] = pipeline
            if pipeline not in self.advertised_pipeline_ref_names.values():
                self.advertised_pipeline_ref_names[
                    f"{building_module_str}.{pipeline.name}"
                ] = pipeline
                self.advertised_pipeline_ref_names_full[
                    f"{building_module_str}.{pipeline.name}"
                ] = module_str
            self.logger.debug(
                f"Adding pipeline {pipeline.name} at {building_module_str}.{pipeline.name}"
            )

    def divide_reference_parts(self, ref_str: str) -> dict[str, str]:
        parts = {"module": None, "pipeline": None, "artifact_filter": None}

        # TODO: check for  historical pipeline name

        for module_name in self.imported_module_names:
            if ref_str.startswith(module_name):
                parts["module"] = module_name
                ref_str = ref_str[len(module_name) :]
                if ref_str.startswith("."):
                    ref_str = ref_str[1:]
                break

        for name in self.pipeline_ref_names:
            if ref_str.startswith(name) and (
                len(ref_str) == len(name) or ref_str[len(name) : len(name) + 1] == "."
            ):
                parts["pipeline"] = self.pipeline_ref_names[name].name
                ref_str = ref_str[len(name) :]
                if ref_str.startswith("."):
                    ref_str = ref_str[1:]
                break
        if parts["pipeline"] is None:
            parts["pipeline"] = ref_str
            return parts

        if ref_str == "":
            parts["artifact_filter"] = None
        else:
            parts["artifact_filter"] = ref_str
        return parts

    def quietly_import_module(self, module_str: str):
        """Doesn't raise an error if the module in module_str isn't found.
        (All other exceptions will still raise)"""
        module = None
        try:
            if self.debug_imports_mode:
                import_times = []

                import inspect

                cwd = os.getcwd()
                old_import = __import__

                def new_import(name, globals=None, locals=None, fromlist=(), level=0):
                    track = False
                    if name not in sys.modules:
                        frame = inspect.currentframe().f_back
                        module_path = frame.f_globals["__file__"]
                        # only track direct imports from our own code (otherwise
                        # way too many that we don't care about)
                        if cwd in module_path:
                            track = True

                    if track:
                        start = time.perf_counter()
                        import_result = old_import(
                            name,
                            globals=globals,
                            locals=locals,
                            fromlist=fromlist,
                            level=level,
                        )
                        end = time.perf_counter()
                        import_times.append(
                            (
                                module_path,
                                name,
                                cf.utils.human_readable_time(end - start),
                            )
                        )
                    else:
                        import_result = old_import(
                            name,
                            globals=globals,
                            locals=locals,
                            fromlist=fromlist,
                            level=level,
                        )
                    return import_result

                import builtins

                builtins.__import__ = new_import

            module = importlib.import_module(module_str)

            if self.debug_imports_mode:
                builtins.__import__ = old_import

                for import_source, import_name, import_time in import_times:
                    self.logger.debug(
                        f"IMPORT TIME: {import_source} - {import_name} - {import_time}"
                    )
                # TODO: print results

        except ModuleNotFoundError as e:
            if not module_str.endswith(e.name) and not module_str.startswith(e.name):
                raise
            pass
        return module

    # def find_pipelines_from_file(self, file_path: str):
    #     with self:
    #         importlib.import_module(file_path)

    # def check_for_existing_run_in_db(self, target_artifact):
    #     pass

    def search_for_db_artifact(self, artifact: cf.Artifact) -> pd.DataFrame:
        with self.db_connection() as db:
            results = db.sql(
                "SELECT * FROM cf_artifact WHERE name = $artifact_name AND hash = $artifact_hash",
                params=dict(
                    artifact_name=artifact.name,
                    artifact_hash=artifact.compute_hash()[0],
                ),
            ).df()
        return results

    def search_for_artifact_generating_run(self, artifact_id) -> pd.DataFrame:
        with self.db_connection() as db:
            results = (
                db.sql(
                    """
                SELECT cf_run.* FROM cf_run
                JOIN cf_artifact ON cf_run.id = cf_artifact.run_id
                WHERE cf_artifact.id = $artifact_id
                """,
                    params=dict(artifact_id=artifact_id),
                )
                .df()
                .iloc[0]
            )
        return results

    def ensure_sys_path(self):
        """Both the project root and the current directory need to be in sys path so that
        pipeline names can be resolved either relative to root or cwd.
        """
        if self._sys_paths_added:
            return
        sys.path.append(self.project_root)
        sys.path.append(os.getcwd())
        self._sys_paths_added = True

    def resolve_dir_paths(self):
        """The configured paths can be defined relative to the project root,
        meaning they need to be resolved before use in case a different working directory.
        """
        if not Path(self.cache_path).is_absolute():
            self.cache_path = str((Path(self.project_root) / self.cache_path).resolve())
        if not Path(self.reports_path).is_absolute():
            self.reports_path = str(
                (Path(self.project_root) / self.reports_path).resolve()
            )
        if not Path(self.logs_path).is_absolute():
            self.logs_path = str((Path(self.project_root) / self.logs_path).resolve())
        if not Path(self.database_path).is_absolute():
            self.database_path = str(
                (Path(self.project_root) / self.database_path).resolve()
            )

        # print(self.cache_path)

    def ensure_dir_paths(self):
        """Make sure all configured paths exist, this assumes resolve_dir_paths has been called."""
        database_dir = Path(self.database_path).parent
        database_dir.mkdir(parents=True, exist_ok=True)
        Path(self.cache_path).mkdir(parents=True, exist_ok=True)
        Path(self.reports_path).mkdir(parents=True, exist_ok=True)
        Path(self.logs_path).mkdir(parents=True, exist_ok=True)

    def ensure_store_tables(self):
        with self.db_connection() as db:
            cf.db_tables.ensure_tables(db)

    # def get_current_stage_artifact_path(self, artifact_index = 0):
    #     artifact = self.current_stage.outputs[artifact_index]
    #     if artifact.cacher is None:
    #         return None
    #     return artifact.cacher.get_path(dry=True)

    def load_artifact_metadata_by_id(self, db_id: UUID, artifact: cf.Artifact) -> bool:
        # returns False if didn't find
        pass

    # TODO: unclear if these should be associated with an pipeline run instead
    # of an pipeline or manager class
    def get_str_timestamp(self, pipeline) -> str:
        """Convert the manager's run timestamp into a string representation."""
        return pipeline.start_timestamp.strftime(TIMESTAMP_FORMAT)

    def get_reference_name(self, pipeline) -> str:
        """Get the reference name of this run in the pipeline registry.

        The format for this name is ``[pipeline_name]_[run_number]_[timestamp]``."""
        return (
            f"{pipeline.name}_{pipeline.run_number}_{self.get_str_timestamp(pipeline)}"
        )

    def get_next_pipeline_run_number(self, pipeline: cf.Pipeline) -> int:
        with self.db_connection() as db:
            num = (
                db.sql(
                    "SELECT MAX(run_number) FROM cf_run WHERE pipeline_name = $pipelinename",
                    params=dict(pipelinename=pipeline.name),
                )
                .limit(1)
                .fetchall()[0][0]
            )
            if num is None:
                num = 0
            return num + 1

    def get_artifact_obj_repr(self, artifact: cf.Artifact) -> str:
        if artifact.obj is None:
            return ""
        display_str = ""
        if type(artifact.obj) in self.repr_functions:
            display_str = self.repr_functions[type(artifact.obj)](artifact.obj)
        else:
            display_str = repr(artifact.obj)
        if len(display_str) >= 100:
            return display_str[:100]
        return display_str

    def record_artifact_used_in_run(self, artifact_id: UUID):
        """Fills the cf_run_artifact table"""
        if not self.currently_recording or self.current_pipeline_run is None:
            return

        run_id = self.current_pipeline_run.db_id
        with self.db_connection() as db:
            exists = (
                db.sql(
                    "SELECT COUNT(1) FROM cf_run_artifact WHERE run_id = $run_id AND artifact_id = $artifact_id",
                    params=dict(artifact_id=artifact_id, run_id=run_id),
                ).fetchall()[0][0]
                == 1
            )

            if not exists:
                db.execute(
                    """
                        INSERT INTO cf_run_artifact (
                            run_id,
                            artifact_id
                        )
                        VALUES (?, ?)
                    """,
                    [run_id, artifact_id],
                )

            stage_id = (
                db.sql(
                    "SELECT stage_id FROM cf_artifact WHERE ID = $artifact_id",
                    params=dict(artifact_id=artifact_id),
                )
                .limit(1)
                .fetchall()[0][0]
            )

        # get it's stage id
        if stage_id is not None:
            self.record_stage_used_in_run(stage_id)

    def record_stage_used_in_run(self, stage_id: UUID):
        """Fills the cf_run_stage table"""
        if not self.currently_recording:
            return

        run_id = self.current_pipeline_run.db_id
        with self.db_connection() as db:
            exists = (
                db.sql(
                    "SELECT COUNT(1) FROM cf_run_stage WHERE run_id = $run_id AND stage_id = $stage_id",
                    params=dict(stage_id=stage_id, run_id=run_id),
                ).fetchall()[0][0]
                == 1
            )

            if not exists:
                db.execute(
                    """
                        INSERT INTO cf_run_stage (
                            run_id,
                            stage_id
                        )
                        VALUES (?, ?)
                    """,
                    [run_id, stage_id],
                )

            stage_dep_df = db.sql(
                "SELECT * FROM cf_stage_input WHERE stage_id = $stage_id",
                params=dict(stage_id=stage_id),
            ).df()

            stage_stage_dep_df = db.sql(
                "SELECT * FROM cf_stage_input_stage WHERE stage_id = $stage_id",
                params=dict(stage_id=stage_id),
            ).df()

        for _, row in stage_dep_df.iterrows():
            self.record_artifact_used_in_run(row.artifact_id)
        for _, row in stage_stage_dep_df.iterrows():
            self.record_stage_used_in_run(row.stage_dependency_id)

    def record_artifact(self, artifact: cf.Artifact):
        if not self.currently_recording:
            return

        artifact_id = uuid4()
        gen_time = datetime.now()

        artifact.db_id = artifact_id
        artifact.generated_time = gen_time

        run_id = artifact.context.db_id if artifact.context is not None else None

        if artifact == self.current_pipeline_run_target:
            self.record_pipeline_run_target(self.current_pipeline_run, artifact)

        cacher_type = None
        cacher_module = None
        cacher_params = None
        if artifact.cacher is not None:
            cacher_type = artifact.cacher.__class__.__name__
            cacher_module = artifact.cacher.__class__.__module__
            cacher_params = artifact.cacher.get_params()

        with self.db_connection() as db:
            db.execute(
                """
                    INSERT INTO cf_artifact (
                        id,
                        stage_id,
                        run_id,
                        name,
                        hash,
                        generated_time,
                        artifact_type,
                        cacher_type,
                        cacher_module,
                        cacher_params,
                        repr,
                        is_list
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    artifact_id,
                    artifact.compute.db_id if artifact.compute is not None else None,
                    run_id,
                    artifact.name,
                    artifact.compute_hash()[0],
                    gen_time,
                    artifact.__class__.__name__,
                    cacher_type,
                    cacher_module,
                    cacher_params,
                    self.get_artifact_obj_repr(artifact),
                    isinstance(artifact, cf.artifact.ArtifactList),
                ],
            )

    def record_stage_artifact_input(
        self, stage: cf.Stage, artifact: cf.Artifact, arg_index: int, arg_name: str
    ):
        if not self.currently_recording:
            return

        with self.db_connection() as db:
            db.execute(
                """
                    INSERT INTO cf_stage_input (
                        stage_id,
                        artifact_id,
                        arg_index,
                        arg_name
                    )
                    VALUES (?, ?, ?, ?)
                """,
                [stage.db_id, artifact.db_id, arg_index, arg_name],
            )

    def record_stage_dependency(self, stage: cf.Stage, dependency_stage: cf.Stage):
        if not self.currently_recording:
            return

        with self.db_connection() as db:
            db.execute(
                """
                    INSERT INTO cf_stage_input_stage (
                        stage_id,
                        stage_dependency_id
                    )
                    VALUES (?, ?)
                """,
                [stage.db_id, dependency_stage.db_id],
            )

    def record_stage(self, stage: cf.Stage):
        if not self.currently_recording:
            return

        self.logger.debug(f"Recording stage {stage.contextualized_name}")

        stage_id = uuid4()
        func_name = stage.name
        hash, hash_debug = stage.compute_hash()
        stage.db_id = stage_id

        self.logger.debug(f"(id: {stage.db_id})")

        run_id = stage.context.db_id if stage.context is not None else None

        func_module = stage.function.__module__

        hash_debug = json.dumps(hash_debug)

        with self.db_connection() as db:
            db.execute(
                """
                    INSERT INTO cf_stage (
                        id,
                        run_id,
                        func_name,
                        func_module,
                        hash,
                        hash_details
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                """,
                [stage_id, run_id, func_name, func_module, hash, hash_debug],
            )

    def record_stage_start(self, stage: cf.Stage):
        if not self.currently_recording:
            return

        start_time = datetime.now()
        with self.db_connection() as db:
            db.sql(
                "UPDATE cf_stage SET start_time = $starttime, WHERE ID = $id",
                params=dict(starttime=start_time, id=stage.db_id),
            )

    def record_stage_completion(self, stage):
        if not self.currently_recording:
            return

        end_time = datetime.now()
        with self.db_connection() as db:
            db.sql(
                "UPDATE cf_stage SET end_time = $endtime, WHERE ID = $id",
                params=dict(endtime=end_time, id=stage.db_id),
            )

    # TODO: is it worth having an pipeline_run object?
    def record_pipeline_run(self, pipeline: cf.Pipeline):
        if not self.currently_recording:
            return

        pipeline_id = uuid4()  # TODO: should base on reference name?
        run_num = self.get_next_pipeline_run_number(pipeline)

        self.logger.info("Collecting environment metadata")
        hostname = gethostname()
        username = getuser()
        commit = cf.utils.get_current_commit()
        is_dirty = cf.utils.check_git_dirty_workingdir()
        patch = cf.utils.get_git_dirty_patch()
        env_info = {
            "os": cf.utils.get_os(),
            "cf": curifactory.__version__,
        }
        pip_env = cf.utils.get_pip_freeze()
        conda_env = cf.utils.get_conda_env()

        pipeline.db_id = pipeline_id
        pipeline.run_number = run_num
        pipeline.start_timestamp = datetime.now()
        pipeline.reference = self.get_reference_name(pipeline)
        pipeline.commit = commit
        pipeline.dirty_workdir = is_dirty
        pipeline.git_diff = patch
        pipeline.pip_env = pip_env
        pipeline.conda_env = conda_env
        pipeline.host_env = env_info
        pipeline.cli = self.current_cli
        pipeline.user = username
        pipeline.host = hostname

        # hash, _ = pipeline.compute_hash()

        cleaned_parameters = pipeline.parameters
        try:
            cleaned_parameters_str = json.dumps(cleaned_parameters, default=repr)
        except TypeError:
            cleaned_parameters_str = json.dumps(
                cleaned_parameters,
                default=repr,
                cls=cf.utils.SafeSerializableDictionary,
            )
        cleaned_parameters = json.loads(cleaned_parameters_str)

        self.logger.info(f"Pipeline run reference name is '{pipeline.reference}'")

        # for parameter in pipeline.parameters:
        #     if isinstance(pipeline.parameter, cf.pipeline.Experiment):
        #         pipeline.parameters[parameter] =

        with self.db_connection() as db:
            db.execute(
                """
                    INSERT INTO cf_run (
                        id,
                        reference,
                        pipeline_class,
                        pipeline_name,
                        run_number,
                        start_time,
                        params,
                        user,
                        hostname,
                        dirty,
                        commit,
                        git_diff,
                        host_env,
                        pip_env,
                        conda_env,
                        cli,
                        global_config
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    pipeline_id,
                    pipeline.reference,
                    pipeline.__class__.__name__,
                    pipeline.name,
                    pipeline.run_number,
                    pipeline.start_timestamp,
                    cleaned_parameters,
                    username,
                    hostname,
                    is_dirty,
                    commit,
                    patch,
                    env_info,
                    pip_env,
                    conda_env,
                    self.current_cli,
                    self.additional_configuration,
                ],
            )

    def record_pipeline_run_target(self, pipeline: cf.Pipeline, target: cf.Artifact):
        if not self.currently_recording:
            return

        with self.db_connection() as db:
            db.sql(
                """UPDATE cf_run SET target_id = $target_id, WHERE ID = $id""",
                params=dict(target_id=target.db_id, id=pipeline.db_id),
            )

    def record_pipeline_run_completion(self, pipeline: cf.Pipeline):
        if not self.currently_recording:
            return

        pipeline.end_timestamp = datetime.now()
        pipeline.succeeded = True
        with self.db_connection() as db:
            db.sql(
                """UPDATE cf_run SET end_time = $endtime, succeeded = true, WHERE ID = $id""",
                params=dict(endtime=pipeline.end_timestamp, id=pipeline.db_id),
            )

    def record_pipeline_failure(self, exception, stack):
        if self.current_pipeline_run_target is None or not self.currently_recording:
            return

        pipeline = self.current_pipeline_run
        pipeline.end_timestamp = datetime.now()
        exception_text = f"{type(exception).__name__}: {str(exception)[:200]}"
        pipeline.succeeded = False
        pipeline.exception = exception_text
        pipeline.exception_stack = stack
        with self.db_connection() as db:
            db.sql(
                """UPDATE cf_run SET
                    end_time = $endtime,
                    succeeded = false,
                    exception = $exception,
                    exception_stack = $exception_stack,
                WHERE ID = $id""",
                params=dict(
                    endtime=pipeline.end_timestamp,
                    id=pipeline.db_id,
                    exception=exception_text,
                    exception_stack=stack,
                ),
            )

    def _export_reference_db_rows(self, reference: str, target_db_path: str):
        with self.db_connection() as db:
            db.execute(f"""ATTACH '{target_db_path}' as external""")
            cf.db_tables.ensure_tables(db, "external.")
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_run
                    SELECT * FROM cf_run
                    WHERE cf_run.reference = '{reference}'
                """
            )
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_artifact
                    SELECT cf_artifact.* FROM cf_artifact
                    JOIN cf_run ON cf_artifact.run_id = cf_run.id
                    WHERE cf_run.reference = '{reference}'
            """
            )
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_stage
                    SELECT cf_stage.* FROM cf_stage
                    JOIN cf_run ON cf_stage.run_id = cf_run.id
                    WHERE cf_run.reference = '{reference}'
            """
            )
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_stage_input
                    SELECT cf_stage_input.* FROM cf_stage_input
                    JOIN cf_stage ON cf_stage_input.stage_id = cf_stage.id
                    JOIN cf_run ON cf_stage.run_id = cf_run.id
                    WHERE cf_run.reference = '{reference}'
            """
            )
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_stage_input_stage
                    SELECT cf_stage_input_stage.* FROM cf_stage_input_stage
                    JOIN cf_stage ON cf_stage_input_stage.stage_id = cf_stage.id
                    JOIN cf_run ON cf_stage.run_id = cf_run.id
                    WHERE cf_run.reference = '{reference}'
            """
            )
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_run_artifact
                    SELECT cf_run_artifact.* FROM cf_run_artifact
                    JOIN cf_artifact ON cf_run_artifact.artifact_id = cf_artifact.id
                    JOIN cf_run ON cf_artifact.run_id = cf_run.id
                    WHERE cf_run.reference = '{reference}'
            """
            )
            db.execute(
                f"""
                INSERT OR IGNORE INTO external.cf_run_stage
                    SELECT cf_run_stage.* FROM cf_run_stage
                    JOIN cf_stage ON cf_run_stage.stage_id = cf_stage.id
                    JOIN cf_run ON cf_stage.run_id = cf_run.id
                    WHERE cf_run.reference = '{reference}'
            """
            )
            db.execute("""DETACH external""")

    def export_run(self, reference: str, target_loc: str = None, use_zip: bool = True):
        if target_loc is None:
            target_loc = self.default_runs_path

        export_path = Path(target_loc) / reference
        export_path.mkdir(parents=True, exist_ok=True)
        (export_path / "logs").mkdir(exist_ok=True)
        (export_path / "reports").mkdir(exist_ok=True)

        ref_pipeline = cf.PipelineFromRef(reference)
        for involved_ref in ref_pipeline.references:
            self._export_reference_db_rows(
                involved_ref, f"{export_path}/export_store.db"
            )

            # copy logs if feasible
            orig_log_path = Path(cf.get_manager().logs_path) / f"{involved_ref}.log"
            if orig_log_path.exists():
                new_log_path = export_path / "logs"
                shutil.copy(str(orig_log_path), str(new_log_path))

            # copy reports if feasible
            orig_report_path = Path(cf.get_manager().reports_path) / reference
            if orig_report_path.exists():
                new_report_path = export_path / "reports" / reference
                shutil.copytree(str(orig_report_path), str(new_report_path))

        cache_path = export_path / "cache"
        cache_path.mkdir(exist_ok=True)

        # copy all cached files as long as wasn't a manual path override
        # TODO: may need to check cacher db_id with what's expected from
        # references above?
        for artifact in ref_pipeline.artifacts:
            if artifact.cacher is not None and artifact.cacher.check(silent=True):
                artifact.cacher.copy(str(cache_path))

        # write a curifactory config for the exported file so you can run cf
        # commands separately inside of it (e.g. `cf db`, `cf reports`, etc.)
        local_config = {
            "database_path": "export_store.db",
            "cache_path": "cache",
            "reports_path": "reports",
            "logs_path": "logs",
        }
        with open(str(export_path / CONFIGURATION_FILE), "w") as outfile:
            json.dump(local_config, outfile, indent=4)

        if use_zip:
            shutil.make_archive(f"{export_path}", "zip", str(export_path))
            shutil.rmtree(export_path)

    def import_run(self, run_loc: str):
        run_loc = Path(run_loc)
        if run_loc.suffix == ".zip":
            new_target = run_loc.with_suffix("")
            shutil.unpack_archive(str(run_loc), str(new_target))
            run_loc = new_target
        # TODO: probably a mistake to assume that reference is just the loc
        # name, should figure out better approach to this.
        shutil.copytree(
            str(run_loc / "cache"), cf.get_manager().cache_path, dirs_exist_ok=True
        )

        shutil.copytree(
            str(run_loc / "logs"), cf.get_manager().logs_path, dirs_exist_ok=True
        )

        shutil.copytree(
            str(run_loc / "reports"), cf.get_manager().reports_path, dirs_exist_ok=True
        )

        # orig_log_path = run_loc / f"{reference}.log"
        # if orig_log_path.exists():
        #     new_log_path = Path(cf.get_manager().logs_path) / f"{reference}.log"
        #     shutil.copy(str(orig_log_path), str(new_log_path))
        #
        # orig_report_path = run_loc / reference
        # if orig_report_path.exists():
        #     new_report_path = Path(cf.get_manager().reports_path) / reference
        #     shutil.copytree(
        #         str(orig_report_path), str(new_report_path), dirs_exist_ok=True
        #     )

        self.import_db(str(run_loc / "export_store.db"))

        cf.reporting.generate_index(save=True)

    def export_db(self, target_db_path: str):
        with self.db_connection() as db:
            db_names = db.sql("SHOW DATABASES;").df().database_name.tolist()
            db_name = db_names[0]  # it should just be the main store
            db.execute(
                f"""
                ATTACH '{target_db_path}' as backup;
                COPY FROM DATABASE {db_name} TO backup;
                DETACH backup;
            """
            )

    def import_db(self, import_db_path: str):
        with self.db_connection() as db:
            db.execute(f"""ATTACH '{import_db_path}' as external""")
            db.execute("""INSERT OR IGNORE INTO cf_run FROM external.cf_run""")
            db.execute("""INSERT OR IGNORE INTO cf_stage FROM external.cf_stage""")
            db.execute(
                """INSERT OR IGNORE INTO cf_artifact FROM external.cf_artifact"""
            )
            db.execute(
                """INSERT OR IGNORE INTO cf_stage_input FROM external.cf_stage_input"""
            )
            db.execute(
                """INSERT OR IGNORE INTO cf_stage_input_stage FROM external.cf_stage_input_stage"""
            )
            db.execute(
                """INSERT OR IGNORE INTO cf_run_artifact FROM external.cf_run_artifact"""
            )
            db.execute(
                """INSERT OR IGNORE INTO cf_run_stage FROM external.cf_run_stage"""
            )
            db.execute("""DETACH external""")

    def db_connection(self):
        return duckdb.connect(self.database_path)

    @property
    def logger(self):
        # TODO: what about logging_initialized?
        if self._logger is None:
            # self.init_cf_logging()
            self.init_logging()
        return self._logger

    def init_root_logging(self):
        """The CLI sets this."""
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)

        rich_log_formatter = logging.Formatter("%(prefix)s%(message)s")
        console_handler = RichHandler(
            console=get_console(),
            show_time=True,
            show_level=True,
            show_path=True,
            rich_tracebacks=True,
            tracebacks_show_locals=True,
            log_time_format="%X",
            keywords=["-----", "=====", ".....", "#####"],
        )
        console_handler.setFormatter(rich_log_formatter)

        # log to file path as well

        root_logger.addHandler(console_handler)

        cf.utils.set_logging_prefix("")

    def init_file_logging(self, run_name):
        # TODO: prob don't need run_name, should already have in current pipeline
        # info
        self.log_file_handler = logging.FileHandler(
            str(Path(self.logs_path) / f"{run_name}.log")
        )
        plain_log_formatter = logging.Formatter(
            # "%(asctime)s [%(levelname)s] {PID:%(process)s} - %(prefix)s%(message)s"
            "%(asctime)s [%(levelname)s] %(prefix)s%(message)s"
        )
        self.log_file_handler.setFormatter(plain_log_formatter)

        # NOTE: for now will log everything, possibly add flags later for
        # controlling if only curifactory stuff gets logged
        # TODO: (2026-08-31) not adding to root logger because if you run a
        # pipeline from a notebook, root logger hasn't been set and log file
        # handling thus isn't working
        root_logger = logging.getLogger()
        root_logger.addHandler(self.log_file_handler)
        # self._logger.addHandler(self.log_file_handler)

    def stop_file_logging(self):
        root_logger = logging.getLogger()
        root_logger.removeHandler(self.log_file_handler)
        # self._logger.removeHandler(self.log_file_handler)
        self.log_file_handler = None

    def init_cf_logging(self):
        cf_logger = logging.getLogger("curifactory")
        # cf_logger.setLevel(logging.INFO)
        # cf_logger.setLevel(logging.DEBUG)
        # NOTE: see https://docs.python.org/3/howto/logging.html#library-config
        # probably don't add a handler by default?
        # cf_logger.addHandler(logging.StreamHandler())
        self._logger = cf_logger
        cf.utils.set_logging_prefix("")

    def init_logging(self):
        # set up root logging
        # self.init_root_logging()
        # set cf specific logging
        self.init_cf_logging()

        # NOTE: if need to disable, use addHandler(logging.NullHandler())

        self.logging_initialized = True

    @classmethod
    def get_manager(cls):
        return MANAGER_CONTEXT.manager

    def __enter__(self):
        MANAGER_CONTEXT._manager = self

    def __exit__(self, exc_type, exc_value, traceback):
        MANAGER_CONTEXT._manager = None

    @staticmethod
    def default_manager():
        """Try to find a config file and if not assume some defaults."""
        config_path = cf.utils.find_root_config(CONFIGURATION_FILE)

        config = {}

        if config_path is not None:
            with open(config_path) as infile:
                try:
                    config = json.load(infile)
                except json.decoder.JSONDecodeError as e:
                    print(f"Failed to load config file at {config_path}: {e}")
                    # print(infile.read())
                    infile.seek(0)
                    lines = infile.readlines()
                    for index, line in enumerate(lines):
                        print(line, end="")
                        if index == e.lineno - 1:
                            print(" " * (e.colno - 1) + "^")
                    exit(1)

        return Manager.from_config(config)

    @staticmethod
    def from_config(config: dict):
        # Allow specifying a python module with a get_manager(config) function
        # that returns a populated manager. (Allows subclassing a manager to
        # override stuff like logging etc.)
        if "manager_module" in config:
            try:
                manager_module = importlib.import_module(config["manager_module"])
            except ImportError:
                raise f"Could not import a manager module from config \"{config['manager_module']}\""
            return manager_module.get_manager(config)
        return Manager(**config)
