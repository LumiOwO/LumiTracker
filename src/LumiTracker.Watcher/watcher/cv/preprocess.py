"""WeMeet content detection, with the original pixel operations preserved."""

import cv2
import numpy as np


class WeMeetContentCropper:
    def __init__(self, ctx):
        self.ctx = ctx
        self.Reset()

    def Reset(self):
        self.content_box = ()
        self.content_not_found_warned = False

    def FindContentBox(self, frame_buffer):
        image_hsv = cv2.cvtColor(frame_buffer, cv2.COLOR_BGR2HSV)

        # Define the two colors to remove in HSV (you'll need to convert RGB to HSV)
        color_1_rgb = np.array([255, 255, 255])  # White (255,255,255)
        color_2_rgb = np.array([45, 48, 51])     # Dark gray (45,48,51)

        # Convert these RGB colors to HSV using OpenCV
        color_1_hsv = cv2.cvtColor(np.uint8([[color_1_rgb]]), cv2.COLOR_RGB2HSV)[0][0]
        color_2_hsv = cv2.cvtColor(np.uint8([[color_2_rgb]]), cv2.COLOR_RGB2HSV)[0][0]

        # Define tolerance (adjust as needed)
        tolerance_hue = 10  # For hue tolerance (higher value means more leniency)
        tolerance_sat_val = 40  # For saturation and value tolerance

        # Define lower and upper bounds for color 1 in HSV
        lower_bound_1 = np.array([0, 0, 255 - tolerance_sat_val])
        upper_bound_1 = np.array([180, tolerance_sat_val, 255])

        # Define lower and upper bounds for color 2 in HSV
        lower_bound_2 = np.array([
            color_2_hsv[0] - tolerance_hue,
            max(0, color_2_hsv[1] - tolerance_sat_val),
            max(0, color_2_hsv[2] - tolerance_sat_val)])
        upper_bound_2 = np.array([
            color_2_hsv[0] + tolerance_hue,
            min(255, color_2_hsv[1] + tolerance_sat_val),
            min(255, color_2_hsv[2] + tolerance_sat_val)])

        # Create masks for both colors
        mask_1 = cv2.inRange(image_hsv, lower_bound_1, upper_bound_1)  # Mask for first color
        mask_2 = cv2.inRange(image_hsv, lower_bound_2, upper_bound_2)  # Mask for second color

        # Combine the two masks
        combined_mask = cv2.bitwise_or(mask_1, mask_2)

        # Invert the mask to keep non-keyed areas
        mask_inv = cv2.bitwise_not(combined_mask)
        mask_inv = cv2.morphologyEx(mask_inv, cv2.MORPH_OPEN, np.ones((5, 5)), iterations=1)
        # SaveImage(mask_inv, "temp/temp1.png", remove_alpha=True)

        height, width = frame_buffer.shape[:2]
        boxes = []
        contours, _ = cv2.findContours(mask_inv, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)  # Get the bounding box coordinates
            if w < width * 0.6 or h < height * 0.6:
                continue
            boxes.append((x, y, w, h))

        if len(boxes) != 1:
            if not self.content_not_found_warned:
                self.ctx.LogWarning(info="[FindContentBox] Failed to find content box.", num_boxes=len(boxes))
                self.content_not_found_warned = True
            return

        left, top, right, bottom = self._RemoveSmallMargins(frame_buffer, boxes[0])
        # if center box too small, regard it as a failure case
        if (right - left <= 200) or (bottom - top <= 200):
            if not self.content_not_found_warned:
                self.ctx.LogWarning(
                    info="[FindContentBox] Found content box, but too small.",
                    box=(left, top, right, bottom),
                    width=right - left,
                    height=bottom - top,
                    )
                self.content_not_found_warned = True
            return
        self.content_box = (left, top, right, bottom)
        self.ctx.LogInfo(
            info=f"[FindContentBox] Content box found.",
            box=(left, top, right, bottom),
            width=right - left,
            height=bottom - top,
            aspect=(right - left) / (bottom - top),
            )

    def _RemoveSmallMargins(self, frame_buffer, box):
        x, y, w, h = box
        # LogDebug(info=f"{(x, y, w, h)}")
        img = frame_buffer[y:y+h, x:x+w]
        image_width, image_height = w, h
        # SaveImage(img, "temp/temp2.png", remove_alpha=True)

        # Convert the image to grayscale
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        # Threshold for dark color (black)
        _, binary = cv2.threshold(gray, 60, 1, cv2.THRESH_BINARY_INV)

        # Get non-zero rows and columns for dark color
        thres = 10
        borders_rows = np.where((binary.sum(axis=1) <= thres) | (binary.sum(axis=1) >= (image_width - thres)))[0]
        borders_cols = np.where((binary.sum(axis=0) <= thres) | (binary.sum(axis=0) >= (image_height - thres)))[0]
        # LogDebug(info=f"{borders_rows=}, {borders_cols=}")

        # Function to find continuous ranges
        def get_continuous_indices(indices):
            if indices.size == 0:
                return []
            return np.split(indices, np.where(np.diff(indices) != 1)[0] + 1)

        # Get continuous rows and columns
        borders_rows = get_continuous_indices(borders_rows)
        borders_cols = get_continuous_indices(borders_cols)
        # LogDebug(info=f"{borders_rows=}, {borders_cols=}")

        top, bottom = 0, image_height
        left, right = 0, image_width
        if len(borders_rows) > 0 and borders_rows[0][0] == 0:
            top = max(int(borders_rows[0][-1]), 0) + 1
        if len(borders_rows) > 0 and borders_rows[-1][-1] == image_height - 1:
            bottom = min(int(borders_rows[-1][0]), image_height)
        if len(borders_cols) > 0 and borders_cols[0][0] == 0:
            left = max(int(borders_cols[0][-1]) + 1, 0)
        if len(borders_cols) > 0 and borders_cols[-1][-1] == image_width - 1:
            right = min(int(borders_cols[-1][0]), image_width)
        # SaveImage(img[top:bottom, left:right], "temp/temp3.png", remove_alpha=True)

        left   += x
        right  += x
        top    += y
        bottom += y
        return (left, top, right, bottom)
