# Credits and licenses

Trailwatch is licensed under the [MIT license](LICENSE). It builds on the work of others:

- **[SpeciesNet](https://github.com/google/cameratrapai)** by Google (Apache License 2.0).
  The decision rules in `custom_components/tactacam_reveal/speciesnet/ensemble.py` are
  rewritten from it. The [model](https://www.kaggle.com/models/google/speciesnet) is
  downloaded from Kaggle at set-up.
- **[MegaDetector](https://github.com/agentmorris/MegaDetector)**, which finds the animals in
  a photo. The model is downloaded from its authors at set-up.
- **[ncnn](https://github.com/Tencent/ncnn)** by Tencent (BSD 3-Clause License) runs both.
- **[Material Design Icons](https://pictogrammers.com)** (Apache License 2.0) in the pages.

"Tactacam" and "Reveal" are trademarks of their owners, and are used here only to say which
cameras this works with.
