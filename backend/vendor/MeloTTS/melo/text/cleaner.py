# 中文裁剪补丁：中文模型实为中英混合模型（api 层把 ZH 映射到 ZH_MIX_EN），
# 保留 chinese 与 chinese_mix 两条路径；日语/韩语/法语/西语模块已随 vendor 精简移除
from . import chinese, chinese_mix
from . import cleaned_text_to_sequence
import copy

language_module_map = {"ZH": chinese, "ZH_MIX_EN": chinese_mix}


def clean_text(text, language):
    language_module = language_module_map[language]
    norm_text = language_module.text_normalize(text)
    phones, tones, word2ph = language_module.g2p(norm_text)
    return norm_text, phones, tones, word2ph


def clean_text_bert(text, language, device=None):
    language_module = language_module_map[language]
    norm_text = language_module.text_normalize(text)
    phones, tones, word2ph = language_module.g2p(norm_text)
    
    word2ph_bak = copy.deepcopy(word2ph)
    for i in range(len(word2ph)):
        word2ph[i] = word2ph[i] * 2
    word2ph[0] += 1
    bert = language_module.get_bert_feature(norm_text, word2ph, device=device)
    
    return norm_text, phones, tones, word2ph_bak, bert


def text_to_sequence(text, language):
    norm_text, phones, tones, word2ph = clean_text(text, language)
    return cleaned_text_to_sequence(phones, tones, language)


if __name__ == "__main__":
    pass