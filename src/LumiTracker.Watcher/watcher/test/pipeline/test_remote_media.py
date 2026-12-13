"""Offline acquisition tests with synthetic MP4s and intercepted download processes."""

import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(REPO / "src/LumiTracker.Watcher/watcher/test")]

import cv2
import numpy as np
from pipeline import config, remote_media as media, runner
import run_pipeline

REMOTE = {"url": "https://www.bilibili.com/video/BV19bCgzLEbo"}
PRIVATE = "PRIVATE_SENTINEL_DO_NOT_EMIT"


def video_case(case_id="one", **kwargs):
    return {"case_id": case_id, "description": "Synthetic remote video", "kind": "video", "adapter": "frame_manager",
            "source": {"root": "media", "path": "nested/video.mp4"}, "remote": copy.deepcopy(REMOTE), **kwargs}


class RemoteMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = REPO / "agent/temp/backend-tests"
        root.mkdir(parents=True, exist_ok=True)
        cls.samples = tempfile.TemporaryDirectory(dir=root)
        sample = Path(cls.samples.name) / "sample.mp4"
        writer = cv2.VideoWriter(str(sample), cv2.VideoWriter_fourcc(*"avc1"), 10, (64, 64))
        cls().assertTrue(writer.isOpened())
        try:
            for value in (40, 80, 120):
                writer.write(np.full((64, 64, 3), value, np.uint8))
        finally:
            writer.release()
        cls.sample_bytes = sample.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.samples.cleanup()

    def setUp(self):
        root = REPO / "agent/temp/backend-tests"
        root.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.env = patch.dict(os.environ, {key: value for key, value in os.environ.items()
                                          if not key.startswith("LUMITRACKER_")}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.repo = patch.object(media, "REPO", self.root)
        self.repo.start()
        self.addCleanup(self.repo.stop)
        self.network = patch.object(media.subprocess, "run", side_effect=AssertionError("Unexpected downloader invocation"))
        self.download = self.network.start()
        self.addCleanup(self.network.stop)
        self.cfg = {"config_loaded": False, "tools": {"yt_dlp": "fake-downloader", "ffmpeg": None},
                    "providers": {p: {"cookies_file": "", "cookies_from_browser": "", "proxy": ""} for p in media.PROVIDERS}}
        self.target = self.root / "media/nested/video.mp4"
        self.sample = self.root / "sample.mp4"
        self.sample.write_bytes(self.sample_bytes)

    def Download(self, argv, **kwargs):
        self.assertEqual(kwargs, {"shell": False, "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace"})
        self.assertIn("--ignore-config", argv)
        self.assertIn("--no-playlist", argv)
        self.assertEqual(argv[-2], "--")
        output = Path(argv[argv.index("-o") + 1].replace("%(ext)s", "mp4"))
        self.assertTrue(output.parent.name.startswith(".fetch_"))
        output.write_bytes(self.sample.read_bytes())
        return SimpleNamespace(returncode=0, stdout=PRIVATE, stderr=PRIVATE)

    def Fetch(self, remote=None, **kwargs):
        return media.ensure_remote_video(self.target, remote or REMOTE, self.cfg, **kwargs)

    def Pack(self, cases):
        (self.root / "cases").mkdir(exist_ok=True)
        config.write_json(self.root / "pack.json", {"schema_version": 1, "pack_id": "test", "asset_roots": {"media": "media"}})
        config.write_json(self.root / "cases/videos.json", cases)
        return config.load_pack(self.root)

    def Cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = runner.main(list(args))
        self.assertNotIn(PRIVATE, stdout.getvalue() + stderr.getvalue())
        return code, json.loads(stdout.getvalue())

    def AssertPrivateFailure(self, action, exception=config.ConfigError):
        with self.assertRaises(exception) as caught:
            action()
        self.assertNotIn(PRIVATE, str(caught.exception))
        self.assertNotIn(str(self.root), str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__ or caught.exception.__context__ is None)

    def TestRemoteSchema(self):
        for provider, domains in media.PROVIDERS.items():
            for domain in domains:
                for host in (domain, "www." + domain, "sub." + domain.upper()):
                    self.assertEqual(media.normalized_remote({"url": "https://" + host + "/video"})["provider"], provider)
        self.assertEqual(media.normalized_remote(REMOTE), dict(REMOTE, provider="bilibili", clip=None, quality="1080p"))
        for quality in ("720p", "1080p", "1440p", "best"):
            media.validate_remote_spec(dict(REMOTE, quality=quality, clip={"start": 0, "end": 1.5}))
        invalid_urls = ("http://b23.tv/x", "file://b23.tv/x", "https://evil.test/x", "https://bilibili.com.evil.test/x",
                        "https://user:password@youtube.com/watch", "https://user@b23.tv/x", "https://[bad",
                        "https://youtube.com/playlist?list=x", "https://www.youtube.com/playlist/", "")
        invalid = [dict(REMOTE, url=url) for url in invalid_urls]
        invalid += [None, {}, [], dict(REMOTE, extra=True), dict(REMOTE, quality="4k"), dict(REMOTE, quality=[])]
        invalid += [dict(REMOTE, clip=clip) for clip in ({}, {"start": 0}, {"start": 0, "end": 1, "extra": 0},
                    {"start": -1, "end": 1}, {"start": 1, "end": 1}, {"start": 2, "end": 1},
                    {"start": True, "end": 2}, {"start": 0, "end": float("inf")}, {"start": float("nan"), "end": 1})]
        for remote in invalid:
            with self.subTest(remote=remote), self.assertRaises(config.ConfigError):
                media.validate_remote_spec(remote)
        with self.assertRaises(config.ConfigError):
            config.validate_case(video_case(kind="frame_observation", adapter="control"))
        media.validate_remote_spec({"url": "https://youtube.com/watch?v=x&list=y"})

    def TestConfigPrecedenceAndPrivacy(self):
        default = self.root / "temp/backend_tests/local_config.json"
        default.parent.mkdir(parents=True)
        env_config, explicit = self.root / "env.json", self.root / "private/explicit.json"
        explicit.parent.mkdir()
        for path, label in ((default, "default"), (env_config, "environment"), (explicit, "explicit")):
            config.write_json(path, {"schema_version": 1, "tools": {"yt_dlp": label + PRIVATE},
                                    "providers": {"bilibili": {"cookies_file": label + PRIVATE}}})
        with patch.object(media.shutil, "which", side_effect=lambda value: value):
            self.assertEqual(media.load_media_config()["tools"]["yt_dlp"], "default" + PRIVATE)
            os.environ["LUMITRACKER_TEST_CONFIG"] = str(env_config)
            self.assertEqual(media.load_media_config()["tools"]["yt_dlp"], "environment" + PRIVATE)
            cfg = media.load_media_config(explicit)
            self.assertEqual(cfg["tools"]["yt_dlp"], "explicit" + PRIVATE)
            self.assertEqual(cfg["providers"]["bilibili"]["cookies_file"], str(explicit.parent / ("explicit" + PRIVATE)))
            del os.environ["LUMITRACKER_TEST_CONFIG"]
            default.unlink()
            for key in ("YT_DLP", "FFMPEG", "BILI_COOKIES", "YT_COOKIES", "BILI_COOKIES_BROWSER", "YT_COOKIES_BROWSER", "BILI_PROXY", "YT_PROXY"):
                os.environ["LUMITRACKER_" + key] = key + PRIVATE
            cfg = media.load_media_config()
            self.assertEqual(cfg["tools"]["yt_dlp"], "YT_DLP" + PRIVATE)
            self.assertEqual(cfg["tools"]["ffmpeg"], "FFMPEG" + PRIVATE)
            for provider, prefix in (("bilibili", "BILI"), ("youtube", "YT")):
                self.assertEqual(cfg["providers"][provider]["cookies_file"], str(self.root / (prefix + "_COOKIES" + PRIVATE)))
                self.assertEqual(cfg["providers"][provider]["cookies_from_browser"], prefix + "_COOKIES_BROWSER" + PRIVATE)
                self.assertEqual(cfg["providers"][provider]["proxy"], prefix + "_PROXY" + PRIVATE)
            summary = media.describe_media_config(cfg)
            self.assertNotIn(PRIVATE, json.dumps(summary))
            self.assertEqual(summary["providers"]["bilibili"], {"cookies_configured": True, "cookies_source": "file", "proxy_configured": True})
            for key in list(os.environ):
                if key.startswith("LUMITRACKER_"):
                    del os.environ[key]
            cfg = media.load_media_config()
            self.assertEqual(cfg["tools"], {"yt_dlp": "yt-dlp", "ffmpeg": "ffmpeg"})
            self.assertFalse(cfg["config_loaded"])
            self.assertEqual(media.describe_media_config(cfg)["providers"]["youtube"]["cookies_source"], "none")
        with patch.object(media.shutil, "which", return_value=None):
            self.assertFalse(media.describe_media_config(media.load_media_config())["yt_dlp_available"])

    def TestConfigFailuresAndDoctor(self):
        path = self.root / (PRIVATE + ".json")
        self.AssertPrivateFailure(lambda: media.load_media_config(path))
        for data in (PRIVATE, '{"' + PRIVATE + '":', '[]', '{"tools": []}', '{"providers":{"bilibili":[]}}',
                     '{"tools":{"yt_dlp": 2}}', '{"providers":{"youtube":{"proxy": 2}}}'):
            path.write_text(data, encoding="utf-8")
            self.AssertPrivateFailure(lambda: media.load_media_config(path))
        with patch.object(media, "read_json", side_effect=PermissionError(PRIVATE)):
            self.AssertPrivateFailure(lambda: media.load_media_config(path))
        code, output = self.Cli("doctor", "--media-config", str(path))
        self.assertEqual(code, 0)
        self.assertEqual(output["remote_media"]["status"], "ERROR")
        with patch.object(media.shutil, "which", return_value=None):
            code, output = self.Cli("doctor")
        self.assertEqual(code, 0)
        self.assertFalse(output["remote_media"]["config_loaded"])

    def TestContainmentAndConflicts(self):
        pack = self.Pack([video_case()])
        for path in ("../escape/new/video.mp4", ".", str(self.root / "outside/video.mp4")):
            case = video_case(source={"root": "media", "path": path})
            with self.subTest(path=path), self.assertRaises(config.ConfigError):
                config.make_plan(pack, case, require_source=False)
            with self.assertRaises(config.ConfigError):
                self.Pack([case])
        self.assertFalse((self.root / "escape").exists())
        first, second = video_case(), video_case("two", source={"root": "media", "path": "nested/../nested/video.mp4"})
        self.assertEqual(len(self.Pack([first, second])["cases"]), 2)
        for change in ({"quality": "720p"}, {"clip": {"start": 0, "end": 2}}, {"url": "https://youtu.be/other"}):
            second["remote"] = dict(REMOTE, **change)
            with self.assertRaises(config.ConfigError):
                self.Pack([first, second])
        self.download.assert_not_called()

    def TestDownloadCacheRefreshAndRelease(self):
        self.download.side_effect = self.Download
        original_capture, original_replace = cv2.VideoCapture, os.replace
        captures = []
        def capture(path):
            cap = original_capture(path)
            captures.append(cap)
            return cap
        def replace(source, destination):
            if Path(destination) == self.target:
                self.assertFalse(captures[-1].isOpened())
                self.assertIs(config.read_json(str(self.target) + ".remote.json")["complete"], False)
            return original_replace(source, destination)
        with patch.object(cv2, "VideoCapture", side_effect=capture), patch.object(media.os, "replace", side_effect=replace):
            self.assertEqual(self.Fetch(), {"status": "downloaded"})
        self.assertTrue(self.target.is_file())
        self.assertEqual(list(self.target.parent.glob(".fetch_*")), [])
        saved = config.read_json(str(self.target) + ".remote.json")
        self.assertEqual(set(saved), {"schema_version", "complete", "provider", "url", "clip", "quality", "fetched_at"})
        self.assertIs(saved["complete"], True)
        self.assertNotIn(PRIVATE, json.dumps(saved))
        self.assertEqual(self.Fetch(offline=True), {"status": "cached"})
        self.assertEqual(self.download.call_count, 1)
        with self.assertRaises(config.ConfigError):
            self.Fetch(dict(REMOTE, quality="720p"))
        self.assertEqual(self.Fetch(dict(REMOTE, quality="720p"), refresh=True)["status"], "downloaded")
        with self.assertRaises(FileNotFoundError):
            self.Fetch(refresh=True, offline=True)
        Path(str(self.target) + ".remote.json").unlink()
        self.cfg["tools"]["yt_dlp"] = None
        self.assertEqual(self.Fetch(offline=True), {"status": "local"})
        self.assertEqual(self.download.call_count, 2)

    def TestCookiesImmutableAndArguments(self):
        cookie = self.root / (PRIVATE + ".txt")
        content = ("# Netscape HTTP Cookie File\n" + PRIVATE).encode()
        cookie.write_bytes(content)
        self.cfg["tools"]["ffmpeg"] = str(self.root / PRIVATE / "ffmpeg-7.1.exe")
        settings = self.cfg["providers"]["bilibili"]
        settings.update(cookies_file=str(cookie), cookies_from_browser=PRIVATE, proxy="http://" + PRIVATE)
        def download(argv, **kwargs):
            disposable = Path(argv[argv.index("--cookies") + 1])
            self.assertNotEqual(disposable, cookie)
            self.assertEqual(disposable.read_bytes(), content)
            disposable.write_text("rewritten", encoding="utf-8")
            self.assertNotIn("--cookies-from-browser", argv)
            self.assertEqual(argv[argv.index("--download-sections") + 1], "*1-2.5")
            self.assertIn("--force-keyframes-at-cuts", argv)
            self.assertEqual(argv[argv.index("--ffmpeg-location") + 1], self.cfg["tools"]["ffmpeg"])
            self.assertEqual(argv[argv.index("--proxy") + 1], "http://" + PRIVATE)
            return self.Download(argv, **kwargs)
        self.download.side_effect = download
        self.Fetch(dict(REMOTE, clip={"start": 1, "end": 2.5}))
        self.assertEqual(cookie.read_bytes(), content)
        self.assertEqual(list(self.target.parent.glob(".fetch_*")), [])
        settings["cookies_file"] = ""
        self.download.side_effect = self.Download
        for quality in ("720p", "1080p", "1440p", "best"):
            self.Fetch(dict(REMOTE, quality=quality), refresh=True)
            argv = self.download.call_args.args[0]
            self.assertEqual(argv[argv.index("--cookies-from-browser") + 1], PRIVATE)
            self.assertNotIn("--download-sections", argv)
            self.assertEqual(argv[argv.index("--merge-output-format") + 1], "mp4")
            self.assertEqual(argv[argv.index("--remux-video") + 1], "mp4")
            selector, sort = argv[argv.index("-f") + 1], argv[argv.index("-S") + 1]
            self.assertTrue(selector.startswith("bv*[vcodec^=avc1]"))
            self.assertIn("ext:mp4:m4a", sort)
            self.assertIn("vcodec:h264", sort)
            if quality == "best":
                self.assertNotIn("height", selector)
                self.assertNotIn("res:", sort)
            else:
                self.assertIn("[height<=" + quality[:-1] + "]", selector)
                self.assertIn("res:" + quality[:-1], sort)

    def TestSanitizedAcquisitionFailures(self):
        self.cfg["tools"]["yt_dlp"] = None
        self.AssertPrivateFailure(self.Fetch, FileNotFoundError)
        self.cfg["tools"]["yt_dlp"] = PRIVATE
        self.AssertPrivateFailure(lambda: self.Fetch(dict(REMOTE, clip={"start": 0, "end": 1})), FileNotFoundError)
        for proxy in ("socks4://" + PRIVATE, "SOCKS5://" + PRIVATE, "socks5h://" + PRIVATE):
            self.cfg["providers"]["bilibili"]["proxy"] = proxy
            self.AssertPrivateFailure(lambda: self.Fetch(dict(REMOTE, clip={"start": 0, "end": 1})))
        self.cfg["providers"]["bilibili"]["proxy"] = ""
        self.cfg["providers"]["bilibili"]["cookies_file"] = str(self.root / PRIVATE)
        self.AssertPrivateFailure(self.Fetch)
        with patch.object(media.shutil, "copyfile", side_effect=PermissionError(PRIVATE)):
            self.AssertPrivateFailure(self.Fetch)
        self.cfg["providers"]["bilibili"]["cookies_file"] = ""
        for error in (OSError(PRIVATE), ValueError(PRIVATE), media.subprocess.SubprocessError(PRIVATE)):
            self.download.side_effect = error
            self.AssertPrivateFailure(self.Fetch)
        self.download.side_effect = None
        self.download.return_value = SimpleNamespace(returncode=1, stdout=PRIVATE, stderr=PRIVATE)
        self.AssertPrivateFailure(self.Fetch)
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.glob(".fetch_*")), [])

    def TestInvalidOutputsPreserveTarget(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"original")
        for mode in ("none", "empty", "multiple", "corrupt"):
            def download(argv, **kwargs):
                output = Path(argv[argv.index("-o") + 1]).parent
                if mode != "none":
                    (output / "video.mp4").write_bytes(b"" if mode == "empty" else b"corrupt")
                if mode == "multiple":
                    (output / "other.mp4").write_bytes(b"other")
                return SimpleNamespace(returncode=0)
            self.download.side_effect = download
            with self.subTest(mode=mode):
                self.AssertPrivateFailure(lambda: self.Fetch(refresh=True))
                self.assertEqual(self.target.read_bytes(), b"original")
                self.assertFalse(Path(str(self.target) + ".remote.json").exists())
        self.download.side_effect = self.Download
        for result in ((False, None), (True, None), (True, np.empty((0, 0)))):
            cap = unittest.mock.Mock()
            cap.isOpened.return_value = True
            cap.read.return_value = result
            with patch.object(cv2, "VideoCapture", return_value=cap):
                self.AssertPrivateFailure(lambda: self.Fetch(refresh=True))
            cap.release.assert_called_once()
        cap.read.side_effect = cv2.error(PRIVATE)
        with patch.object(cv2, "VideoCapture", return_value=cap):
            self.AssertPrivateFailure(lambda: self.Fetch(refresh=True))

    def TestInterruptedPublication(self):
        self.download.side_effect = self.Download
        self.Fetch()
        original = os.replace
        for failure in ("video", "final_sidecar"):
            count = 0
            def replace(source, destination):
                nonlocal count
                count += 1
                if count == (2 if failure == "video" else 3):
                    raise OSError(PRIVATE)
                return original(source, destination)
            with patch.object(media.os, "replace", side_effect=replace):
                self.AssertPrivateFailure(lambda: self.Fetch(refresh=True))
            self.assertIs(config.read_json(str(self.target) + ".remote.json")["complete"], False)
            with self.assertRaises(FileNotFoundError):
                self.Fetch(offline=True)
            self.assertEqual(self.Fetch()["status"], "downloaded")
        Path(str(self.target) + ".remote.json").write_text(PRIVATE, encoding="utf-8")
        self.AssertPrivateFailure(self.Fetch)

    def TestRunnerDeduplicationAndInvalidPlanIsolation(self):
        cases = [video_case(), video_case("two", source={"root": "media", "path": "nested/../nested/video.mp4"}),
                 video_case("three", source={"root": "media", "path": "other.mp4"}, remote=dict(REMOTE, clip={"start": 0, "end": 1})),
                 video_case("disabled", enabled=False, source={"root": "media", "path": "disabled.mp4"}),
                 video_case("bad-profile", profile="missing", source={"root": "media", "path": "invalid.mp4"})]
        pack = self.Pack(cases)
        cases.append(video_case("escape", source={"root": "media", "path": "../escape/video.mp4"}))
        self.cfg["tools"]["ffmpeg"] = "ffmpeg"
        self.download.side_effect = self.Download
        args = runner.parser().parse_args(["run", "--all", "--no-visualization"])
        def execute(work):
            self.assertEqual(self.download.call_count, 2)
            self.assertTrue(Path(work[0]["source_path"]).is_file())
            return {"id": work[0]["id"], "status": "OBSERVED"}
        with patch.object(runner, "load_media_config", return_value=self.cfg) as load, patch.object(runner, "execute_case", side_effect=execute), \
                patch.object(runner, "output_report", side_effect=lambda report, *args: report):
            report = runner.run_cases(pack, cases, args)
        load.assert_called_once()
        self.assertEqual([r["status"] for r in report["results"]], ["OBSERVED", "OBSERVED", "OBSERVED", "SKIP", "ERROR", "ERROR"])
        self.assertEqual(self.download.call_count, 2)
        self.assertFalse((self.root / "escape").exists())

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive destinations")
    def TestWindowsCaseVariantTargets(self):
        cases = [video_case(source={"root": "media", "path": "nested/Video.mp4"}), video_case("two")]
        conflict = copy.deepcopy(cases)
        conflict[1]["remote"]["quality"] = "720p"
        with self.assertRaises(config.ConfigError):
            self.Pack(conflict)
        pack = self.Pack(cases)
        args = runner.parser().parse_args(["run", "--all", "--no-visualization"])
        self.download.side_effect = OSError(PRIVATE)
        with patch.object(runner, "load_media_config", return_value=self.cfg), \
                patch.object(runner, "output_report", side_effect=lambda report, *args: report):
            report = runner.run_cases(pack, cases, args)
        self.assertEqual([r["status"] for r in report["results"]], ["ERROR", "ERROR"])
        self.assertTrue(all(PRIVATE not in r["reason"] for r in report["results"]))
        self.assertEqual(self.download.call_count, 1)
        self.download.reset_mock()
        self.download.side_effect = self.Download
        with patch.object(runner, "load_media_config", return_value=self.cfg):
            code, output = self.Cli("fetch", "--pack", str(self.root), "--all")
        self.assertEqual(code, 0)
        self.assertEqual([r["remote_media"]["status"] for r in output["results"]], ["downloaded", "downloaded"])
        self.assertEqual(self.download.call_count, 1)

    def TestBadConfigDoesNotBlockLocalCacheOrOffline(self):
        cases = [video_case("local", tags=["ready"]),
                 video_case("cached", tags=["ready"], source={"root": "media", "path": "cached.mp4"}),
                 video_case("missing", source={"root": "media", "path": "missing.mp4"}),
                 video_case("optional", required=False, source={"root": "media", "path": "optional.mp4"})]
        pack = self.Pack(cases)
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(self.sample.read_bytes())
        cached = self.root / "media/cached.mp4"
        cached.write_bytes(self.sample.read_bytes())
        config.write_json(str(cached) + ".remote.json", dict(media.normalized_remote(REMOTE), complete=True))
        private_config = self.root / (PRIVATE + ".json")
        for malformed in (False, True):
            if malformed:
                private_config.write_text(PRIVATE, encoding="utf-8")
            with self.subTest(malformed=malformed), patch.object(runner, "load_media_config", wraps=media.load_media_config) as load:
                code, output = self.Cli("fetch", "--pack", str(self.root), "--tag", "ready", "--media-config", str(private_config))
                self.assertEqual(code, 0)
                self.assertEqual([r["remote_media"]["status"] for r in output["results"]], ["local", "cached"])
                args = runner.parser().parse_args(["run", "--all", "--offline", "--no-visualization",
                                                  "--media-config", str(private_config)])
                with patch.object(runner, "execute_case", side_effect=lambda work: {"id": work[0]["id"], "status": "OBSERVED"}), \
                        patch.object(runner, "output_report", side_effect=lambda report, *args: report):
                    report = runner.run_cases(pack, cases, args)
                self.assertEqual([r["status"] for r in report["results"]], ["OBSERVED", "OBSERVED", "ERROR", "SKIP"])
                self.assertTrue(all(r["reason"].startswith("FileNotFoundError:") for r in report["results"][2:]))
                args.refresh_media = True
                plans, results, fetched = runner.prepare_media(pack, cases, args)
                self.assertEqual((plans, fetched), ([], {}))
                self.assertEqual([r["status"] for r in results], ["ERROR", "ERROR", "ERROR", "SKIP"])
                load.assert_not_called()
                args.offline = False
                plans, results, fetched = runner.prepare_media(pack, cases[2:], args)
                self.assertEqual((plans, fetched), ([], {}))
                self.assertEqual([r["status"] for r in results], ["ERROR", "ERROR"])
                self.assertTrue(all(PRIVATE not in r["reason"] for r in results))
                load.assert_called_once_with(str(private_config))
        self.download.assert_not_called()

    def TestValidateFetchAndOfflineRun(self):
        pack = self.Pack([video_case(), video_case("optional"), video_case("local", remote=REMOTE, source={"root": "media", "path": "local.mp4"})])
        (self.root / "media").mkdir()
        (self.root / "media/local.mp4").write_bytes(self.sample.read_bytes())
        code, output = self.Cli("validate", "--pack", str(self.root), "--all", "--media-config", str(self.root / PRIVATE))
        self.assertEqual(code, 0)
        self.assertEqual([r["remote_cached"] for r in output["results"]], [False, False, True])
        self.download.assert_not_called()
        (self.root / "suites").mkdir()
        config.write_json(self.root / "suites/offline.json", {"suite_id": "offline", "cases": ["one", {"case_id": "optional", "required": False}, "local"]})
        def execute(work):
            return {"id": work[0]["id"], "status": "OBSERVED"}
        with patch.object(runner, "load_media_config", return_value=self.cfg), patch.object(runner, "execute_case", side_effect=execute):
            code, output = self.Cli("run", "--pack", str(self.root), "--suite", "offline", "--offline", "--no-visualization")
        self.assertEqual(code, 2)
        self.assertEqual([r["status"] for r in output["results"]], ["ERROR", "SKIP", "OBSERVED"])
        self.download.assert_not_called()
        self.download.side_effect = self.Download
        with patch.object(runner, "load_media_config", return_value=self.cfg):
            code, output = self.Cli("fetch", "--pack", str(self.root), "--all")
            self.assertEqual(code, 0)
            self.assertEqual([r["remote_media"]["status"] for r in output["results"]], ["downloaded", "downloaded", "local"])
            self.assertEqual(self.download.call_count, 1)
            code, output = self.Cli("fetch", "--pack", str(self.root), "--case", "one", "--refresh-media")
            self.assertEqual(code, 0)
            self.assertEqual(self.download.call_count, 2)
            with patch.object(runner, "execute_case", side_effect=execute):
                code, output = self.Cli("run", "--pack", str(self.root), "--all", "--offline", "--no-visualization")
            self.assertEqual(code, 3)
            self.assertEqual(self.download.call_count, 2)
        code, output = self.Cli("validate", "--pack", str(self.root), "--all")
        self.assertTrue(all(r["remote_cached"] for r in output["results"]))

    def TestFetchFailureAndLocalSelection(self):
        case = video_case("local", source={"root": "media", "path": "local.mp4"})
        del case["remote"]
        self.Pack([video_case(), case])
        with patch.object(runner, "load_media_config", return_value=self.cfg):
            self.download.side_effect = OSError(PRIVATE)
            code, output = self.Cli("fetch", "--pack", str(self.root), "--all")
        self.assertEqual(code, 2)
        self.assertEqual([r["status"] for r in output["results"]], ["ERROR", "SKIP"])

    def TestFailureReportsDoNotLeak(self):
        pack = self.Pack([video_case()])
        args = runner.parser().parse_args(["run", "--all", "--visualization"])
        self.cfg["tools"]["yt_dlp"] = str(self.root / PRIVATE)
        self.cfg["providers"]["bilibili"]["proxy"] = "http://" + PRIVATE
        self.download.side_effect = OSError(PRIVATE)
        with patch.object(runner, "load_media_config", return_value=self.cfg), patch.object(runner, "RUNS", self.root / "runs"):
            report = runner.run_cases(pack, list(pack["cases"].values()), args)
        self.assertEqual(report["results"][0]["status"], "ERROR")
        for name in ("report.json", "report.html"):
            self.assertNotIn(PRIVATE, (Path(report["run_dir"]) / name).read_text(encoding="utf-8"))

    def TestBootstrapPaths(self):
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            for flag in ("--tape-dir", "--media-config", "--pack", "--run", "--expectations", "--base", "--target", "--review"):
                for equals in (False, True):
                    argv = ["run_pipeline.py", "doctor"] + ([flag + "=relative.json"] if equals else [flag, "relative.json"])
                    with patch.object(sys, "argv", argv), patch.object(sys, "path", list(sys.path)):
                        os.chdir(self.root)
                        run_pipeline.bootstrap()
                        self.assertEqual(sys.argv[-1], (flag + "=" if equals else "") + str(self.root / "relative.json"))
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
