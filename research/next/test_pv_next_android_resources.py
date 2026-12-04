import unittest

from pv_next_android_resources import memory_sample, service_snapshot


def stat(pid, start):
    return f"{pid} (ordinary ) process) S " + " ".join(["0"] * 18 + [str(start)])


def memory(first, last):
    return (f"__PV_STAT__\n{first}\n__PV_STATUS__\nUid:\t10497\t10497\t10497\t10497\n"
            f"VmHWM:\t240 kB\n__PV_PSS__\nPss: 100 kB\n__PV_END__\n{last}")


def service(component, *, pid=17, foreground="true", notification=27000):
    return (f"  * ServiceRecord{{abc u0 {component} c:com.stt.mobile}}\n"
            "    packageName=com.stt.mobile\n"
            "    processName=com.stt.mobile\n"
            f"    app=ProcessRecord{{def {pid}:com.stt.mobile/u0a497}}\n"
            f"    isForeground={foreground} foregroundId={notification} types=0x00000001\n")


ACTIVE = "  User 0 active services:\n"


class AndroidResourceTests(unittest.TestCase):
    def test_same_process_counter_bracket_and_kib_conversion(self):
        before = stat(17, 504)
        sample = memory_sample(memory(before, before), 17, 504)
        self.assertEqual(sample["android_peak_rss_bytes"], 240 * 1024)
        self.assertEqual(sample["android_pss_bytes"], 100 * 1024)
        self.assertEqual(sample["uid"], 10497)

    def test_rejects_pid_reuse_and_wrong_units(self):
        before = stat(17, 504)
        with self.assertRaisesRegex(ValueError, "changed during memory read"):
            memory_sample(memory(before, stat(17, 505)), 17, 504)
        with self.assertRaisesRegex(ValueError, "changed during memory read"):
            memory_sample(memory(before, before), 17, 505)
        with self.assertRaisesRegex(ValueError, "resource field"):
            memory_sample(memory(before, before).replace("240 kB", "240 B"), 17, 504)

    def test_checks_exact_service_record_pid_and_foreground_state(self):
        component = "com.stt.mobile/.SttForegroundService"
        source = ACTIVE + service("com.stt.mobile/.OtherService", pid=19) + service(component)
        self.assertTrue(service_snapshot(source, 17, 10497)["android_foreground_service"])
        crlf = service_snapshot(source.replace("\n", "\r\n"), 17, 10497)
        self.assertTrue(crlf["android_foreground_service"])
        self.assertNotEqual(crlf["raw_sha256"], service_snapshot(source, 17)["raw_sha256"])
        with self.assertRaisesRegex(ValueError, "another process"):
            service_snapshot(source, 19)
        with self.assertRaisesRegex(ValueError, "another process"):
            service_snapshot(source, 17, 10498)
        for raw in (service(component, foreground="false"), service(component, notification=13)):
            with self.assertRaisesRegex(ValueError, "not foreground"):
                service_snapshot(ACTIVE + raw, 17)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            service_snapshot(source + service(component), 17)

    def test_does_not_take_foreground_fields_from_another_section(self):
        raw = ACTIVE + service("com.stt.mobile/.SttForegroundService")
        raw, foreground = raw.split("    isForeground", 1)
        raw += "  User 10 active services:\n    isForeground" + foreground
        with self.assertRaisesRegex(ValueError, "resource field"):
            service_snapshot(raw, 17)


if __name__ == "__main__":
    unittest.main()
