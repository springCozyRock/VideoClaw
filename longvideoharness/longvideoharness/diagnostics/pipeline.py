"""Route diagnostic commands. Implementations live in diagnostics.commands."""
from longvideoharness.diagnostics.commands.batch_contract import batch_main, batch_trace, run_case
from longvideoharness.diagnostics.commands.close_repair_loop import close_loop, loop_main
from longvideoharness.diagnostics.commands.scan_episode import scan_main
from longvideoharness.diagnostics.commands.trace_finding import diagnosis_main
from longvideoharness.diagnostics.commands.write_report_json import atomic, merge_problems, save


def main():
    import sys
    if "--close-loop" in sys.argv:
        loop_main()
    elif "--batch" in sys.argv:
        sys.argv.remove("--batch")
        batch_main()
    elif "--issues" in sys.argv:
        from longvideoharness.diagnostics.diagnosis.issues import main as issues_main
        issues_main()
    elif any(flag in sys.argv for flag in ("--trace", "--audit", "--validation-spec")):
        diagnosis_main()
    else:
        scan_main()


if __name__ == "__main__":
    main()
