import asyncio
import sys
import time

from hybriddev.core.proc import run_capture, stream_lines

PY = sys.executable


async def test_capture_output_exit_code_and_missing_binary():
    rc, out, err = await run_capture([PY, "-c", "import sys; print('hi'); print('e', file=sys.stderr); sys.exit(3)"])
    assert (rc, out.strip(), err.strip()) == (3, "hi", "e")
    assert (await run_capture(["definitely-not-a-binary-xyz"]))[0] == 127


async def test_timeout_kills_child():
    t0 = time.time()
    rc, _, err = await run_capture([PY, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert rc == -1 and "timed out" in err and time.time() - t0 < 10


async def test_cancellation_kills_child_and_never_wedges_the_loop():
    task = asyncio.create_task(run_capture([PY, "-c", "import time; time.sleep(30)"]))
    await asyncio.sleep(0.3)
    task.cancel()
    t0 = time.time()
    try:
        await asyncio.wait_for(task, 5)
    except asyncio.CancelledError:
        pass
    assert task.cancelled() and time.time() - t0 < 5


async def test_cancel_at_many_instants_during_startup():
    for d in (0, 0.0002, 0.0005, 0.001, 0.003):   # regression: asyncio's own subprocess setup used to wedge when cancelled here
        task = asyncio.create_task(run_capture([PY, "-c", "pass"]))
        await asyncio.sleep(d)
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)


async def test_stream_lines_yields_in_order_then_exit():
    items = [i async for i in stream_lines([PY, "-c", "import sys; print('a'); print('b'); print('boom', file=sys.stderr); sys.exit(2)"])]
    assert [i for i in items if i[0] == "out"] == [("out", "a"), ("out", "b")]
    assert ("err", "boom\n") in items and items[-1] == ("exit", "2")


async def test_stream_closing_kills_child():
    gen = stream_lines([PY, "-c", "import time\nprint('x', flush=True)\ntime.sleep(30)"])
    assert (await gen.__anext__()) == ("out", "x")
    t0 = time.time()
    await gen.aclose()
    assert time.time() - t0 < 5
