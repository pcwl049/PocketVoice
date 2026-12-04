#pragma once

#include <string>
#include <functional>
#include <vector>
#include <chrono>
#include <cstdint>

namespace stt {

class OscSender {
public:
    using DatagramObserver = std::function<void(const std::vector<uint8_t>&, bool)>;

    OscSender();
    ~OscSender();
    
    bool init(const std::string& ip, int port);
    bool canSendChatBox() const;
    bool sendChatBox(const std::string& text, bool immediate = true);
    bool sendChatBoxObserved(const std::string& text, bool immediate, const DatagramObserver& observe);
    bool sendChatBox(const std::wstring& text, bool immediate = true);
    bool sendTyping(bool typing);
    void clearChatBox();
    static std::vector<uint8_t> encodeChatBox(const std::string& text, bool immediate);
    
private:
    bool canSendChatBox(std::chrono::steady_clock::time_point now) const;
    bool send(const std::vector<uint8_t>& data);
    
    struct Impl;
    Impl* m_impl = nullptr;
    
    std::string m_ip;
    int m_port = 9000;
    std::chrono::steady_clock::time_point m_lastSendTime;
};

}
