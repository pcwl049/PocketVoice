"""Cache the trained draft's per-layer K/V for verified target feature rows."""
import math

import torch
from torch.nn.functional import scaled_dot_product_attention

from model.dflash import apply_rope, rope_cos_sin


class DraftContextCache:
    def __init__(self, draft):
        self.draft = draft
        self.history = {}
        self.length = 0

    def propose(self, embedding, new_features, anchor, position, head_rows):
        count = new_features.shape[1]
        if count == 0 or self.length + count != position:
            raise ValueError("New draft context rows do not end at the anchor")
        draft = self.draft
        cfg = draft.cfg
        ids = torch.full((1, cfg.block_size), cfg.mask_token_id)
        ids[0, 0] = anchor
        hidden = embedding[ids]
        ctx = draft.hidden_norm(draft.fc(new_features))
        context_rope = rope_cos_sin(torch.arange(self.length, position)[None], cfg.head_dim, cfg.rope_theta, hidden.dtype)
        block_rope = rope_cos_sin(torch.arange(position, position+cfg.block_size)[None], cfg.head_dim, cfg.rope_theta, hidden.dtype)
        for i, layer in enumerate(draft.layers):
            attn = layer.self_attn
            def project_kv(x, rope):
                shape = (1, x.shape[1], attn.nkv, attn.hd)
                key = attn.k_norm(attn.k_proj(x).view(shape)).transpose(1, 2)
                value = attn.v_proj(x).view(shape).transpose(1, 2)
                return apply_rope(key, *rope), value

            k, v = project_kv(ctx, context_rope)
            if self.length:
                old_k, old_v = self.history[i]
                k, v = torch.cat((old_k, k), dim=2), torch.cat((old_v, v), dim=2)
            self.history[i] = k, v
            x = layer.input_layernorm(hidden)
            block_k, block_v = project_kv(x, block_rope)
            q = attn.q_norm(attn.q_proj(x).view(1, cfg.block_size, attn.nh, attn.hd)).transpose(1, 2)
            rep = attn.nh // attn.nkv
            output = scaled_dot_product_attention(
                apply_rope(q, *block_rope), torch.cat((k, block_k), 2).repeat_interleave(rep, 1),
                torch.cat((v, block_v), 2).repeat_interleave(rep, 1), scale=1/math.sqrt(attn.hd))
            hidden = hidden + attn.o_proj(output.transpose(1, 2).reshape_as(hidden))
            hidden = hidden + layer.mlp(layer.post_attention_layernorm(hidden))
        self.length = position
        states = draft.norm(hidden)[:, 1:1+head_rows]
        return (states @ embedding.T).argmax(-1)[0].tolist()
