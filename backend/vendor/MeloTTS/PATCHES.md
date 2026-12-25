# MeloTTS vendor 裁剪说明

来源 myshell-ai/MeloTTS（MIT 许可，见 LICENSE），克隆时的 main 分支。
本目录只保留中文语音合成（melo.api，language="ZH"）所需的代码。

## 精简内容

- 删除训练侧文件：train.py、train.sh、preprocess_text.py、data_utils.py、losses.py、
  init_downloads.py、data/、app.py（gradio 界面）、main.py（命令行入口）
- 删除日语/韩语/法语/西语语言模块与配套（japanese、korean、french、spanish、
  cleaner_multiling、fr_phonemizer、es_phonemizer、各 *_bert、ko_dictionary）
  及其词典数据（cmudict 之外的法语示例语料约 12MB）
- 保留中文与中英混合链路：chinese.py、chinese_mix.py、english.py（含
  english_utils/ 与 cmudict 词典约 10MB）、chinese_bert.py、cleaner.py、
  symbols.py、tone_sandhi.py、opencpop-strict.txt，以及 melo 根部推理链路
  （api.py、models.py、utils.py、commons.py、modules.py、attentions.py、
  transforms.py、split_utils.py、download_utils.py、mel_processing.py、
  monotonic_align/、configs/）

## 代码补丁（三处）

1. text/cleaner.py：language_module_map 只保留 ZH 与 ZH_MIX_EN。中文模型在
   api 层被映射为 ZH_MIX_EN（api.py：'ZH_MIX_EN' if language == 'ZH'），
   混合路径必须保留；其余语言在模块导入期就会被无条件 import，全部裁掉
2. text/english.py：原文件从 .japanese 导入 distribute_phone（一个 6 行纯
   函数），为甩开日语词典依赖（mecab/pyopenjtalk），该函数原样落在
   english.py 内
3. text/__init__.py：get_bert 只保留中文与中英混合两个 BERT 分支（原函数体
   每次调用都会 import 已移除的其它语言 bert 模块）

## 依赖约定

依赖不使用上游 requirements.txt（含 gradio、tensorboard、mecab 等推理不需要
的组件），由本项目 pyproject.toml 声明推理所需子集：torch 与 torchaudio
（CPU 版，钉 <2.16：torch 2.16 移除了 torch.jit.script，上游 commons.py
依赖它）、librosa、soundfile、scipy、transformers、cached-path、
huggingface-hub、loguru、pypinyin、cn2an、jieba、tqdm、g2p-en、inflect、
num2words、eng-to-ipa、unidecode。transformers 不按上游钉 4.27.4（其
tokenizers 约束在 Python 3.12 无轮子），中文 BERT 调用的是稳定 API。

运行期数据（不在本目录）：

- HuggingFace 缓存：MeloTTS-Chinese 模型（约 340MB）、bert-base-multilingual-
  uncased（混合路径 BERT 特征用）
- NLTK 数据 ~/nltk_data：g2p_en 需要 averaged_perceptron_tagger 与 cmudict。
  本机代理访问 raw.githubusercontent.com 不通，数据取自 HuggingFace 镜像仓
  SpicyqSama007/nltk_data（经 huggingface_hub 下载）；nltk 会拒绝读取组/其
  他用户可写的目录，需 chmod -R go-w

引入方式：app/tts/engine.py 把本目录加入 sys.path，不走 pip 安装（上游
setup.py 的 install_requires 会拖入全部训练依赖，post-install 还会下载
日语 unidic 词典）。

## 2026-12-25 BERT 加载 meta 残留自愈

transformers（5.24，accelerate 未安装）偶发把 BertForMaskedLM 缺失的绑定权重
（cls.predictions.decoder.weight/bias）留在 meta 设备上，后续 `.to(device)` 抛
「Cannot copy out of meta tensor」，视频配音失败。chinese_bert.get_bert_feature
的加载处增加检测与重试：加载后检查 meta 参数，有残留即重新加载（最多 3 次，
重载成功实测一次即愈），三次仍失败才抛错让视频任务显式失败。附带把
from_pretrained 与 .to 拆开（原一行链式调用无法插入检测）。
