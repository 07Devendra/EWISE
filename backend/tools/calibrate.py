import cv2
import sys
import json
import time
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config.json"

def main():
    cfg    = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    source = sys.argv[1] if len(sys.argv) > 1 else cfg.get("camera_url", "http://10.207.28.135:8080/video")

    src = int(source) if source.isdigit() else source
    cap = cv2.VideoCapture(src)
    if not cap.isOpened():
        print(f"Error: Could not open camera at{src}")
        return

    window = "EWISE Calibrator"
    cv2.namedWindow(window, cv2.WINDOW_NORMAL)

    state    = 0   # 0 = draw Platform ROI, 1 = draw LCD ROI, 2 = done
    drawing  = False
    ix, iy   = -1, -1
    cx, cy   = -1, -1
    plat_box = None
    lcd_box  = None

    def on_mouse(event, x, y, flags, param):
        nonlocal drawing, ix, iy, cx, cy, plat_box, lcd_box
        if event == cv2.EVENT_LBUTTONDOWN:
            drawing, ix, iy, cx, cy = True, x, y, x, y
        elif event == cv2.EVENT_MOUSEMOVE and drawing:
            cx, cy = x, y
        elif event == cv2.EVENT_LBUTTONUP:
            drawing, cx, cy = False, x, y
            x1, x2 = min(ix, x), max(ix, x)
            y1, y2 = min(iy, y), max(iy, y)
            if (x2 - x1) > 10 and (y2 - y1) > 10:
                if   state == 0: plat_box = (x1, y1, x2, y2)
                elif state == 1: lcd_box  = (x1, y1, x2, y2)

    cv2.setMouseCallback(window, on_mouse)

    print("\n--- EWISE CALIBRATION ---")
    print("Step 1: Drag a box around the PLATFORM, press ENTER.")
    print("Step 2: Drag a box around the LCD display, press ENTER.")
    print("Press R to redraw, Q/ESC to cancel.")
    print("--------------------------\n")

    while state < 2:
        ret, frame = cap.read()
        if not ret:
            time.sleep(0.05)
            continue

        display = frame.copy()
        if plat_box: cv2.rectangle(display, plat_box[:2], plat_box[2:], (0, 255, 255), 2)
        if lcd_box:  cv2.rectangle(display, lcd_box[:2],  lcd_box[2:],  (0, 0, 255),   2)
        if drawing:
            color = (0, 255, 255) if state == 0 else (0, 0, 255)
            cv2.rectangle(display, (ix, iy), (cx, cy), color, 2)

        label = "STEP 1: Drag PLATFORM box. ENTER to confirm." if state == 0 \
           else "STEP 2: Drag LCD box. ENTER to confirm."
        cv2.putText(display, label, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (0, 255, 255) if state == 0 else (0, 0, 255), 2)
        cv2.imshow(window, display)

        key = cv2.waitKey(1) & 0xFF
        if key == 13:    # ENTER
            if state == 0 and plat_box: state = 1
            elif state == 0: print("Draw the platform box first!")
            elif state == 1 and lcd_box: state = 2
            elif state == 1: print("Draw the LCD box first!")
        elif key == ord('r'):
            if state == 0: plat_box = None
            else:          lcd_box  = None
        elif key in (27, ord('q')):
            print("Calibration cancelled.")
            break

    cap.release()
    cv2.destroyAllWindows()

    if state == 2:
        # Load existing config (keep camera_url), update ROIs
        cfg = {}
        if CONFIG_PATH.exists():
            cfg = json.loads(CONFIG_PATH.read_text())
        cfg["platform_roi"] = list(plat_box)
        cfg["lcd_roi"]      = list(lcd_box)
        CONFIG_PATH.write_text(json.dumps(cfg, indent=4))
        print(f"\nSaved to {CONFIG_PATH}")
        print(f"  Platform: {plat_box}")
        print(f"  LCD:      {lcd_box}")

if __name__ == "__main__":
    main()
