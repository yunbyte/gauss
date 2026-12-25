import torch
import sys
from transformers import AutoTokenizer, AutoModelForMaskedLM


# model_id = 'hfl/chinese-roberta-wwm-ext-large'
local_path = "./bert/chinese-roberta-wwm-ext-large"


tokenizers = {}
models = {}

def get_bert_feature(text, word2ph, device=None, model_id='hfl/chinese-roberta-wwm-ext-large'):
    if model_id not in models:
        # 补丁：transformers 偶发把缺失的绑定权重（cls.predictions.decoder.*，
        # 与输入词向量共享存储）留在 meta 设备上，随后 .to(device) 抛
        # 「Cannot copy out of meta tensor」且视频配音失败（间歇出现）。
        # 自愈分层：先调用 transformers 自己的 tie_weights（从真实词向量
        # 物化绑定权重，值正确）；仍有 meta 残留则重新加载；最多 3 轮。
        model = None
        for attempt in range(3):
            model = AutoModelForMaskedLM.from_pretrained(model_id)
            meta_params = [n for n, p in model.named_parameters() if p.device.type == "meta"]
            if not meta_params:
                break
            print(
                f"[bert-load] 第 {attempt + 1} 次加载残留 meta 参数 {len(meta_params)} 个，尝试 tie_weights 自愈",
                flush=True,
            )
            try:
                model.tie_weights()
                meta_params = [n for n, p in model.named_parameters() if p.device.type == "meta"]
            except Exception:
                meta_params = [n for n, p in model.named_parameters() if p.device.type == "meta"]
            if not meta_params:
                print("[bert-load] tie_weights 自愈成功", flush=True)
                break
            print(
                f"[bert-load] 自愈后仍残留 {len(meta_params)} 个，重新加载",
                flush=True,
            )
            del model
            import gc

            gc.collect()
            model = None
        if model is None:
            raise RuntimeError(
                "BERT 连续 3 轮加载残留 meta 参数（transformers 偶发问题），请重试"
            )
        models[model_id] = model.to(device)
        tokenizers[model_id] = AutoTokenizer.from_pretrained(model_id)
    model = models[model_id]
    tokenizer = tokenizers[model_id]

    if (
        sys.platform == "darwin"
        and torch.backends.mps.is_available()
        and device == "cpu"
    ):
        device = "mps"
    if not device:
        device = "cuda"

    with torch.no_grad():
        inputs = tokenizer(text, return_tensors="pt")
        for i in inputs:
            inputs[i] = inputs[i].to(device)
        res = model(**inputs, output_hidden_states=True)
        res = torch.cat(res["hidden_states"][-3:-2], -1)[0].cpu()
    # import pdb; pdb.set_trace()
    # assert len(word2ph) == len(text) + 2
    word2phone = word2ph
    phone_level_feature = []
    for i in range(len(word2phone)):
        repeat_feature = res[i].repeat(word2phone[i], 1)
        phone_level_feature.append(repeat_feature)

    phone_level_feature = torch.cat(phone_level_feature, dim=0)
    return phone_level_feature.T


if __name__ == "__main__":
    import torch

    word_level_feature = torch.rand(38, 1024)  # 12个词,每个词1024维特征
    word2phone = [
        1,
        2,
        1,
        2,
        2,
        1,
        2,
        2,
        1,
        2,
        2,
        1,
        2,
        2,
        2,
        2,
        2,
        1,
        1,
        2,
        2,
        1,
        2,
        2,
        2,
        2,
        1,
        2,
        2,
        2,
        2,
        2,
        1,
        2,
        2,
        2,
        2,
        1,
    ]

    # 计算总帧数
    total_frames = sum(word2phone)
    print(word_level_feature.shape)
    print(word2phone)
    phone_level_feature = []
    for i in range(len(word2phone)):
        print(word_level_feature[i].shape)

        # 对每个词重复word2phone[i]次
        repeat_feature = word_level_feature[i].repeat(word2phone[i], 1)
        phone_level_feature.append(repeat_feature)

    phone_level_feature = torch.cat(phone_level_feature, dim=0)
    print(phone_level_feature.shape)  # torch.Size([36, 1024])
