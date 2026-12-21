"""RGB Restormer v1.0 inference following Zamir et al., CVPR 2022.

Architecture and checkpoint keys from https://github.com/swz30/Restormer.
Only the two single-image deblurring tasks use this adapter.

MIT License
Copyright (c) 2022 Syed Waqas Zamir and contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import torch
from torch import nn
from torch.nn import functional as F


def _conv(inputs, outputs, size=1, *, depthwise=False):
    return nn.Conv2d(inputs, outputs, size, padding=size // 2, groups=inputs if depthwise else 1, bias=False)


class _Norm(nn.Module):
    def __init__(self, channels):
        super().__init__()
        self.body = nn.LayerNorm(channels)

    def forward(self, image):
        return self.body(image.movedim(1, -1)).movedim(-1, 1)


class _ChannelAttention(nn.Module):
    def __init__(self, channels, heads):
        super().__init__()
        self.heads = heads
        self.temperature = nn.Parameter(torch.ones(heads, 1, 1))
        self.qkv = _conv(channels, 3 * channels)
        self.qkv_dwconv = _conv(3 * channels, 3 * channels, 3, depthwise=True)
        self.project_out = _conv(channels, channels)

    def forward(self, image):
        batch, channels, height, width = image.shape
        projected = self.qkv_dwconv(self.qkv(image))
        q, k, v = projected.reshape(batch, 3, self.heads, channels // self.heads, height * width).unbind(1)
        affinity = F.normalize(q, dim=-1) @ F.normalize(k, dim=-1).transpose(-1, -2)
        weights = (affinity * self.temperature).softmax(dim=-1)
        return self.project_out((weights @ v).reshape_as(image))


class _FeedForward(nn.Module):
    def __init__(self, channels):
        super().__init__()
        hidden = int(2.66 * channels)
        self.project_in = _conv(channels, 2 * hidden)
        self.dwconv = _conv(2 * hidden, 2 * hidden, 3, depthwise=True)
        self.project_out = _conv(hidden, channels)

    def forward(self, image):
        gate, values = self.dwconv(self.project_in(image)).chunk(2, dim=1)
        return self.project_out(F.gelu(gate) * values)


class _Block(nn.Module):
    def __init__(self, channels, heads):
        super().__init__()
        self.norm1 = _Norm(channels)
        self.attn = _ChannelAttention(channels, heads)
        self.norm2 = _Norm(channels)
        self.ffn = _FeedForward(channels)

    def forward(self, image):
        image = image + self.attn(self.norm1(image))
        return image + self.ffn(self.norm2(image))


def _blocks(channels, heads, count):
    return nn.Sequential(*(_Block(channels, heads) for _ in range(count)))


class _Resample(nn.Module):
    def __init__(self, channels, *, up=False):
        super().__init__()
        outputs = channels * 2 if up else channels // 2
        self.body = nn.Sequential(_conv(channels, outputs, 3), nn.PixelShuffle(2) if up else nn.PixelUnshuffle(2))

    def forward(self, image):
        return self.body(image)


class Restormer(nn.Module):
    def __init__(self):
        super().__init__()
        self.patch_embed = nn.Module()
        self.patch_embed.proj = _conv(3, 48, 3)
        self.encoder_level1 = _blocks(48, 1, 4)
        self.down1_2 = _Resample(48)
        self.encoder_level2 = _blocks(96, 2, 6)
        self.down2_3 = _Resample(96)
        self.encoder_level3 = _blocks(192, 4, 6)
        self.down3_4 = _Resample(192)
        self.latent = _blocks(384, 8, 8)
        self.up4_3 = _Resample(384, up=True)
        self.reduce_chan_level3 = _conv(384, 192)
        self.decoder_level3 = _blocks(192, 4, 6)
        self.up3_2 = _Resample(192, up=True)
        self.reduce_chan_level2 = _conv(192, 96)
        self.decoder_level2 = _blocks(96, 2, 6)
        self.up2_1 = _Resample(96, up=True)
        self.decoder_level1 = _blocks(96, 1, 4)
        self.refinement = _blocks(96, 1, 4)
        self.output = _conv(96, 3, 3)

    def forward(self, image):
        first = self.encoder_level1(self.patch_embed.proj(image))
        second = self.encoder_level2(self.down1_2(first))
        third = self.encoder_level3(self.down2_3(second))
        coarse = self.latent(self.down3_4(third))
        merged = self.reduce_chan_level3(torch.cat((self.up4_3(coarse), third), dim=1))
        middle = self.decoder_level3(merged)
        merged = self.reduce_chan_level2(torch.cat((self.up3_2(middle), second), dim=1))
        fine = self.decoder_level2(merged)
        detail = self.decoder_level1(torch.cat((self.up2_1(fine), first), dim=1))
        return image + self.output(self.refinement(detail))


def load_network(path, device):
    network = Restormer()
    weights = torch.load(path, map_location="cpu", weights_only=True)["params"]
    network.load_state_dict(weights, strict=True)
    return network.eval().to(device=device, memory_format=torch.channels_last)
