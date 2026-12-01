#pragma once

#include <cstddef>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <span>
#include <stdexcept>
#include <vector>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

class EmbeddingTable {
public:
    EmbeddingTable(const std::filesystem::path& path, size_t bytes, bool useMapping, size_t cachedRows = 0)
        : bytes_(bytes), cache_(cachedRows) {
        if (!useMapping) {
            stream_.open(path,std::ios::binary);
            if (!stream_) throw std::runtime_error("Cannot read embedding table");
            return;
        }

        const int file = open(path.c_str(),O_RDONLY | O_CLOEXEC);
        if (file < 0) throw std::runtime_error("Cannot open embedding table");
        struct stat status{};
        const bool valid = fstat(file,&status) == 0 && S_ISREG(status.st_mode) &&
                           status.st_size >= 0 && static_cast<size_t>(status.st_size) >= bytes_;
        void* address = valid ? mmap(nullptr,bytes_,PROT_READ,MAP_PRIVATE,file,0) : MAP_FAILED;
        close(file);
        if (address == MAP_FAILED) throw std::runtime_error("Cannot map embedding table");
        mapping_ = address;
    }

    ~EmbeddingTable() {
        if (mapping_ != MAP_FAILED) munmap(mapping_,bytes_);
    }

    EmbeddingTable(const EmbeddingTable&) = delete;
    EmbeddingTable& operator=(const EmbeddingTable&) = delete;

    void read(size_t offset, std::span<std::byte> row) {
        if (offset > bytes_ || row.size() > bytes_ - offset) {
            throw std::runtime_error("Embedding row exceeds table");
        }
        CacheEntry* entry = nullptr;
        if (!cache_.empty() && !row.empty()) {
            entry = &cache_[offset / row.size() % cache_.size()];
            if (entry->offset == offset && entry->value.size() == row.size()) {
                std::memcpy(row.data(),entry->value.data(),row.size());
                ++cacheHits_;
                return;
            }
            ++cacheMisses_;
        }
        if (mapping_ != MAP_FAILED) {
            const auto* source = static_cast<const std::byte*>(mapping_);
            std::memcpy(row.data(),source+offset,row.size());
        } else {
            stream_.seekg(static_cast<std::streamoff>(offset));
            if (!stream_.read(reinterpret_cast<char*>(row.data()),static_cast<std::streamsize>(row.size()))) {
                throw std::runtime_error("Cannot read embedding row");
            }
        }
        if (entry) {
            entry->value.assign(row.begin(),row.end());
            entry->offset = offset;
        }
    }

    size_t cacheHits() const { return cacheHits_; }
    size_t cacheMisses() const { return cacheMisses_; }

private:
    struct CacheEntry {
        size_t offset = 0;
        std::vector<std::byte> value;
    };

    const size_t bytes_;
    std::vector<CacheEntry> cache_;
    size_t cacheHits_ = 0;
    size_t cacheMisses_ = 0;
    std::ifstream stream_;
    void* mapping_ = MAP_FAILED;
};
