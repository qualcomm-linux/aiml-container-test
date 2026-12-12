#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

ARTIFACT_HOST = "qli-prod-artifacts.qualcomm.com"
ARTIFACT_BUCKET = "qcom-prd-gh-artifacts"


class TemplateError(ValueError):
    pass


def validate_artifacts_url(url, repository, run_id, run_attempt):
    """Require the private artifact prefix of this workflow run.

    LAVA downloads it with the submitter's QLIAuthorization token, so the URL
    itself carries no credentials and can appear in a public job definition.
    """
    parsed = urlsplit(url)
    path_match = re.fullmatch(
        rf"/{ARTIFACT_BUCKET}/{re.escape(repository)}/"
        rf"{re.escape(str(run_id))}-([1-9][0-9]*)/",
        parsed.path,
    )
    if (
        parsed.scheme != "https"
        or parsed.netloc != ARTIFACT_HOST
        or parsed.query
        or parsed.fragment
        or path_match is None
        or int(path_match.group(1)) > int(run_attempt)
    ):
        raise TemplateError(f"artifacts URL failed validation: {url!r}")


def render(contents, replacements):
    for key, value in replacements.items():
        placeholder = f"{{{{{key}}}}}"
        if placeholder not in contents:
            raise TemplateError(f"missing expected placeholder: {placeholder}")
        contents = contents.replace(placeholder, value)
    unresolved = re.findall(r"{{[^{}]+}}", contents)
    if unresolved:
        raise TemplateError(f"unresolved placeholders: {', '.join(unresolved)}")
    return contents


def parse_assignment(value):
    key, separator, content = value.partition("=")
    if not separator or re.fullmatch(r"[A-Z][A-Z0-9_]*", key) is None:
        raise argparse.ArgumentTypeError(f"expected KEY=VALUE, got {value!r}")
    return key, content


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Fill in a LAVA job template and validate its artifacts URL"
    )
    parser.add_argument("template", type=Path)
    parser.add_argument("--output", type=Path, help="defaults to editing in place")
    parser.add_argument(
        "--set",
        dest="assignments",
        action="append",
        type=parse_assignment,
        default=[],
        metavar="KEY=VALUE",
    )
    parser.add_argument(
        "--artifacts-url-key",
        help="placeholder whose value must be this run's private artifacts URL",
    )
    parser.add_argument("--repository")
    parser.add_argument("--run-id")
    parser.add_argument("--run-attempt")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    replacements = dict(args.assignments)
    try:
        if args.artifacts_url_key:
            missing = [
                name
                for name in ("repository", "run_id", "run_attempt")
                if not getattr(args, name)
            ]
            if missing:
                raise TemplateError(
                    "--artifacts-url-key requires "
                    + ", ".join(f"--{name.replace('_', '-')}" for name in missing)
                )
            if args.artifacts_url_key not in replacements:
                raise TemplateError(f"no value set for {args.artifacts_url_key}")
            validate_artifacts_url(
                replacements[args.artifacts_url_key],
                args.repository,
                args.run_id,
                args.run_attempt,
            )
        contents = render(args.template.read_text(encoding="utf-8"), replacements)
    except (OSError, TemplateError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    (args.output or args.template).write_text(contents, encoding="utf-8")
    print(f"Prepared LAVA definition at {args.output or args.template}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
