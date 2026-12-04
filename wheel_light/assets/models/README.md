# OpenCV face detection and eyelid landmarks

## Photo classifier backbone

`mobilenet_v2-b0353104.pth` is the ImageNet MobileNetV2 V1 state dictionary from
[the official Torchvision model](https://docs.pytorch.org/vision/0.13/models/generated/torchvision.models.mobilenet_v2.html).
Source: [PyTorch weights](https://download.pytorch.org/models/mobilenet_v2-b0353104.pth).
Size: 14,212,972 bytes. SHA-256:
`b03531047ffacf1e2488318dcd2aba1126cde36e3bfe1aa5cb07700aeeee9889`.
Downloaded and hash-checked on 2026-10-29. The feature layers stay frozen;
only the three-class linear head is trained on local labelled face crops.
Training/export was tested with torch 1.12.1 and torchvision 0.13.1.
Pillow handles image decoding; the optional torchvision image extension is not used.
Training writes `drowsy.pt` with embedded metadata and a `drowsy.json` sidecar.
Neither training nor inference uploads photos or camera frames.

## SSD face detector

The OpenCV backend now prefers the ResNet-10 SSD face detector from the
[OpenCV face detector sample](https://github.com/opencv/opencv/tree/4.5.1/samples/dnn/face_detector).
It replaces the frontal-only Haar face-box stage; the LBF eye and pose measurements remain separate.
The bundled FP16 weights are expanded/used by OpenCV's CPU DNN backend; no GPU or MediaPipe is needed.

| File | Source | Bytes | SHA-256 |
|---|---|---:|---|
| `face_detector_deploy.prototxt` | [OpenCV 4.5.1](https://raw.githubusercontent.com/opencv/opencv/4.5.1/samples/dnn/face_detector/deploy.prototxt) | 28,104 | `dcd661dc48fc9de0a341db1f666a2164ea63a67265c7f779bc12d6b3f2fa67e9` |
| `res10_300x300_ssd_iter_140000_fp16.caffemodel` | [OpenCV third-party model](https://raw.githubusercontent.com/opencv/opencv_3rdparty/dnn_samples_face_detector_20180205_fp16/res10_300x300_ssd_iter_140000_fp16.caffemodel) | 5,351,047 | `510ffd2471bd81e3fcc88a5beb4eae4fb445ccf8333ebc54e7302b83f4158a76` |

Preprocessing follows OpenCV's [`opencv_fd` model description](https://github.com/opencv/opencv/blob/4.5.1/samples/dnn/models.yml):
300x300 BGR input, scale 1, mean (104, 177, 123). Confidence must be at least 0.7;
boxes are clipped to the image and must be at least 30x30 pixels.
The model is loaded locally, without downloading or uploading camera images at runtime.
Model loading and inference have been checked with the installed OpenCV 4.5.1;
head-turn coverage and performance still require testing on the actual camera/Pi.

`--face-detector dnn` requires these files. `auto` prefers them and warns before
falling back to Haar if initialization fails; `haar` explicitly selects the old detector.

## LBF eyelid landmarks

`lbfmodel.yaml` is the 68-point LBF face landmark model referenced by the
[OpenCV Python sample](https://github.com/opencv/opencv_contrib/blob/4.x/modules/face/samples/landmarks_demo.py).

- Source: https://raw.githubusercontent.com/kurnianggoro/GSOC2017/master/data/lbfmodel.yaml
- Size: 56,375,857 bytes
- SHA-256: `70dd8b1657c42d1595d6bd13d97d932877b3bed54a95d3c4733a0f740d1fd66b`

The OpenCV backend loads this local file without downloading anything at runtime.
It measures the two eyelid contours using the eye aspect ratio (EAR) from
[Soukupova and Cech, 2016](https://vision.fe.uni-lj.si/cvww2016/proceedings/papers/05.pdf).
Pupil direction is not an input to the opening calculation. This implementation
uses EAR thresholds and hysteresis, not the paper's temporal SVM classifier.
The default EAR thresholds are starting values that may need adjustment for
the person, lighting, camera angle, and resolution.
