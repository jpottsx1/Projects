// A time-map stretch with Signalsmith Stretch (MIT), for loudnesslab/warp.py.
//
//   warp_stretch <channels> <rate> <length_in> <length_out> <map.txt> <in.f32> <out.f32>
//
// in.f32 is length_in frames of interleaved float32; out.f32 is written as
// exactly length_out frames the same way. map.txt is Rubber Band's time-map
// format, one "source target" pair of sample frames per line, rising: the
// fixed points of the stretch. Between them (and from 0 to the first, and
// from the last to the ends) the stretch is linear.
//
// Signalsmith has no time map of its own: a stretch is input and output
// blocks of different lengths, and the rate follows from them. So the
// output is made in short blocks (BLOCK frames), and each is handed the
// input that brings the stretcher's own processing time to where the map
// says that output belongs -- the recipe in the library's cmd/main.cpp,
// with the map in place of its fixed ratio: outputSeek() at the start,
// process() in blocks, flush() for the last interval.
//
// Built by warp.py on first use (clang++, Accelerate), into a cache folder.

#include "signalsmith-stretch.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <string>
#include <vector>

using Stretch = signalsmith::stretch::SignalsmithStretch<float>;

static const int BLOCK = 256;

struct Planar {
	std::vector<std::vector<float>> *data;
	long offset;
	float *operator[](int c) { return (*data)[c].data() + offset; }
	const float *operator[](int c) const { return (*data)[c].data() + offset; }
};

static int fail(const std::string &why) {
	std::fprintf(stderr, "warp_stretch: %s\n", why.c_str());
	return 1;
}

int main(int argc, char **argv) {
	if (argc != 8) {
		return fail("usage: warp_stretch <channels> <rate> <length_in> <length_out> <map.txt> <in.f32> <out.f32>");
	}
	int channels = std::atoi(argv[1]);
	double rate = std::atof(argv[2]);
	long lengthIn = std::atol(argv[3]);
	long lengthOut = std::atol(argv[4]);
	if (channels < 1 || rate <= 0 || lengthIn < 1 || lengthOut < 1) return fail("bad sizes");

	// The map, output -> input, with both ends pinned.
	std::vector<double> src{0.0}, dst{0.0};
	{
		std::ifstream map(argv[5]);
		if (!map) return fail("cannot read the map");
		double s, t;
		while (map >> s >> t) {
			if (s <= src.back() || t <= dst.back()) return fail("the map must rise");
			src.push_back(s);
			dst.push_back(t);
		}
		if (src.back() >= lengthIn || dst.back() >= lengthOut) return fail("the map runs past the ends");
		src.push_back(double(lengthIn));
		dst.push_back(double(lengthOut));
	}
	auto inputAt = [&](double out) -> double {
		// Past the end, carry on at the last segment's rate.
		size_t k = 1;
		while (k + 1 < dst.size() && dst[k] < out) ++k;
		double f = (out - dst[k - 1]) / (dst[k] - dst[k - 1]);
		return src[k - 1] + f * (src[k] - src[k - 1]);
	};

	// Read the input, planar.
	std::vector<std::vector<float>> input(channels), output(channels);
	{
		std::vector<float> inter(size_t(lengthIn) * channels);
		FILE *f = std::fopen(argv[6], "rb");
		if (!f) return fail("cannot read the input");
		size_t got = std::fread(inter.data(), sizeof(float), inter.size(), f);
		std::fclose(f);
		if (got != inter.size()) return fail("the input is shorter than length_in");
		for (int c = 0; c < channels; ++c) {
			input[c].resize(size_t(lengthIn));
			for (long i = 0; i < lengthIn; ++i) input[c][i] = inter[size_t(i) * channels + c];
		}
	}
	for (auto &o : output) o.assign(size_t(lengthOut), 0.0f);

	Stretch stretch;
	stretch.presetDefault(channels, float(rate));

	// Enough silence after the end for the last process() and the seek.
	long pad = long(inputAt(double(lengthOut + stretch.outputLatency())) + 0.5)
		+ stretch.inputLatency() + stretch.seekLength() + BLOCK - lengthIn;
	if (pad > 0) for (auto &c : input) c.resize(size_t(lengthIn + pad), 0.0f);

	// Start: the playback rate at the beginning of the map.
	double startRate = (src[1] - src[0]) / (dst[1] - dst[0]);
	long consumed = stretch.outputSeekLength(float(startRate));
	stretch.outputSeek(Planar{&input, 0}, int(consumed));

	long last = lengthOut - stretch.intervalSamples();
	long done = 0;
	while (done < last) {
		long end = std::min(done + BLOCK, last);
		double processing = double(end + stretch.outputLatency());
		long needed = long(std::lround(inputAt(processing))) + stretch.inputLatency();
		long feed = std::max(0L, needed - consumed);
		stretch.process(Planar{&input, consumed}, int(feed), Planar{&output, done}, int(end - done));
		consumed += feed;
		done = end;
	}
	stretch.flush(Planar{&output, done}, int(lengthOut - done));

	std::vector<float> inter(size_t(lengthOut) * channels);
	for (int c = 0; c < channels; ++c)
		for (long i = 0; i < lengthOut; ++i) inter[size_t(i) * channels + c] = output[c][i];
	FILE *f = std::fopen(argv[7], "wb");
	if (!f) return fail("cannot write the output");
	size_t put = std::fwrite(inter.data(), sizeof(float), inter.size(), f);
	std::fclose(f);
	return put == inter.size() ? 0 : fail("short write");
}
