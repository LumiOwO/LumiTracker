"""Manual frame inspection through the same sensors used by live capture."""

import argparse
import cv2

from watcher.engine.frame_manager import FrameManager


def inspect_sensor(name):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    frame = cv2.imread(args.image, cv2.IMREAD_COLOR)
    if frame is None:
        parser.error("Could not read the image")
    frame = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
    manager = FrameManager()
    manager.ctx.cfg.DEBUG = True
    manager.Resize(frame.shape[1], frame.shape[0])
    sensor = getattr(manager.sensors, {"card_flow": "center", "round": "round_turn"}.get(name, name))
    sensor.SetFrameBuffer(frame)
    boxes = []
    if name == "card_flow":
        boxes, costs = sensor.DetectCenterCards()
        manager.ctx.LogDebug(count=len(boxes), costs=costs)
    elif name == "card_back":
        detected, distance = sensor.DetectHistory()
        manager.ctx.LogDebug(history=detected, distance=distance)
        boxes = [sensor.history_box, sensor.my_card_back_box, sensor.op_card_back_box]
    elif name == "round":
        box = sensor.crop_box
        round_num = sensor.DetectCurrentRound(frame[box.top:box.bottom, box.left:box.right])
        turn, distance = sensor.DetectTurn()
        manager.ctx.LogDebug(round=round_num, turn=turn.name, distance=distance)
        boxes = [box, sensor.turn_crop_box]
    else:
        method = {"game_start": "DetectStart", "game_over": "DetectGameResult", "game_phase": "DetectGamePhase"}[name]
        result, distance = getattr(sensor, method)()
        manager.ctx.LogDebug(result=getattr(result, "name", result), distance=float(distance))
        boxes = [sensor.crop_box]
    preview = frame[:, :, :3].copy()
    for box in boxes:
        cv2.rectangle(preview, (box.left, box.top), (box.right, box.bottom), (0, 255, 0), 2)
    if args.output:
        cv2.imwrite(args.output, preview)
    elif hasattr(cv2, "imshow"):
        cv2.imshow(name, preview)
        cv2.waitKey(0)
        cv2.destroyAllWindows()
