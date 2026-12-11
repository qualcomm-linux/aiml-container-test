#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

S3_BUCKET = "qcom-prd-gh-artifacts"
MAX_PRESIGN_EXPIRY = 21600


class TemplateError(ValueError):
    pass


def validate_presigned_url(url, repository, run_id, run_attempt, artifact):
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    valid_host = hostname == f"{S3_BUCKET}.s3.amazonaws.com" or (
        hostname.startswith(f"{S3_BUCKET}.s3.") and hostname.endswith(".amazonaws.com")
    )
    path_match = re.fullmatch(
        rf"/{re.escape(repository)}/{re.escape(str(run_id))}-([1-9][0-9]*)/"
        rf"{re.escape(artifact)}",
        parsed.path,
    )
    query = parse_qs(parsed.query)
    try:
        expires = int(query.get("X-Amz-Expires", ["0"])[0])
    except ValueError:
        expires = 0
    if (
        parsed.scheme != "https"
        or not valid_host
        or path_match is None
        or int(path_match.group(1)) > int(run_attempt)
        or "X-Amz-Signature" not in query
        or not 0 < expires <= MAX_PRESIGN_EXPIRY
    ):
        raise TemplateError("test repository URL failed validation")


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
        description="Fill in a LAVA job template and validate its download URL"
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
        "--set-env",
        dest="env_assignments",
        action="append",
        type=parse_assignment,
        default=[],
        metavar="KEY=ENVVAR",
        help="take the value from an environment variable to keep it out of argv",
    )
    parser.add_argument(
        "--presigned-url-key",
        help="placeholder whose value must be a presigned URL for this run",
    )
    parser.add_argument("--artifact", help="expected artifact file name")
    parser.add_argument("--repository")
    parser.add_argument("--run-id")
    parser.add_argument("--run-attempt")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    replacements = dict(args.assignments)
    try:
        for key, variable in args.env_assignments:
            if variable not in os.environ:
                raise TemplateError(f"environment variable {variable} is not set")
            replacements[key] = os.environ[variable]
        if args.presigned_url_key:
            missing = [
                name
                for name in ("artifact", "repository", "run_id", "run_attempt")
                if not getattr(args, name)
            ]
            if missing:
                raise TemplateError(
                    "--presigned-url-key requires "
                    + ", ".join(f"--{name.replace('_', '-')}" for name in missing)
                )
            if args.presigned_url_key not in replacements:
                raise TemplateError(f"no value set for {args.presigned_url_key}")
            validate_presigned_url(
                replacements[args.presigned_url_key],
                args.repository,
                args.run_id,
                args.run_attempt,
                args.artifact,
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
