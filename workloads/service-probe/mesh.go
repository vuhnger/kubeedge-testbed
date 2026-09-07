package main

import (
	"bufio"
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

const (
	tcpTableFile  = "net/tcp"
	tcp6TableFile = "net/tcp6"

	tcpStateEstablished = "01"

	tcpColumnLocal      = 1
	tcpColumnRemote     = 2
	tcpColumnState      = 3
	tcpColumnQueues     = 4
	tcpColumnRetransmit = 6
	tcpColumnCount      = 7

	directionInbound  = "inbound"
	directionOutbound = "outbound"

	ipv4HexLength = 8
	ipv6HexLength = 32
	ipv6WordBytes = 4
)

type MeshPeer struct {
	Peer         string `json:"peer"`
	PeerPort     int    `json:"peerPort"`
	Direction    string `json:"direction"`
	TxQueueBytes uint64 `json:"txQueueBytes"`
	RxQueueBytes uint64 `json:"rxQueueBytes"`
	Retransmits  uint64 `json:"retransmits"`
}

type MeshLayer struct {
	ProcRoot   string
	TunnelPort int
}

func (MeshLayer) Name() string {
	return layerMesh
}

func (layer MeshLayer) Sample(context.Context) LayerSample {
	peers := []MeshPeer{}

	ipv4Peers, err := layer.tunnelSocketsIn(tcpTableFile)
	if err != nil {
		return LayerSample{Items: peers, Err: err}
	}
	peers = append(peers, ipv4Peers...)

	ipv6Peers, err := layer.tunnelSocketsIn(tcp6TableFile)
	if err != nil && !errors.Is(err, errUnavailable) {
		return LayerSample{Items: peers, Err: err}
	}
	peers = append(peers, ipv6Peers...)

	return LayerSample{Items: peers}
}

func (layer MeshLayer) tunnelSocketsIn(table string) ([]MeshPeer, error) {
	path := filepath.Join(layer.ProcRoot, table)
	file, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("%w: %s is missing", errUnavailable, path)
	}
	if err != nil {
		return nil, fmt.Errorf("opening %s: %w", path, err)
	}
	defer func() { _ = file.Close() }()

	peers := make([]MeshPeer, 0)
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		peer, isTunnelSocket, err := layer.parseSocketLine(scanner.Text())
		if err != nil {
			return nil, fmt.Errorf("parsing %s: %w", path, err)
		}
		if isTunnelSocket {
			peers = append(peers, peer)
		}
	}
	if err := scanner.Err(); err != nil {
		return nil, fmt.Errorf("reading %s: %w", path, err)
	}
	return peers, nil
}

func (layer MeshLayer) parseSocketLine(line string) (peer MeshPeer, isTunnelSocket bool, err error) {
	fields := strings.Fields(line)
	if len(fields) < tcpColumnCount || !strings.HasSuffix(fields[0], ":") {
		return MeshPeer{}, false, nil
	}
	if fields[tcpColumnState] != tcpStateEstablished {
		return MeshPeer{}, false, nil
	}

	_, localPort, err := parseHexSocketAddress(fields[tcpColumnLocal])
	if err != nil {
		return MeshPeer{}, false, err
	}
	remoteAddress, remotePort, err := parseHexSocketAddress(fields[tcpColumnRemote])
	if err != nil {
		return MeshPeer{}, false, err
	}

	direction, isTunnelSocket := layer.directionOf(localPort, remotePort)
	if !isTunnelSocket {
		return MeshPeer{}, false, nil
	}

	txQueue, rxQueue, err := parseHexQueues(fields[tcpColumnQueues])
	if err != nil {
		return MeshPeer{}, false, err
	}
	retransmits, err := strconv.ParseUint(fields[tcpColumnRetransmit], 16, 64)
	if err != nil {
		return MeshPeer{}, false, fmt.Errorf("retrnsmt %q: %w", fields[tcpColumnRetransmit], err)
	}

	return MeshPeer{
		Peer:         remoteAddress,
		PeerPort:     remotePort,
		Direction:    direction,
		TxQueueBytes: txQueue,
		RxQueueBytes: rxQueue,
		Retransmits:  retransmits,
	}, true, nil
}

func (layer MeshLayer) directionOf(localPort int, remotePort int) (direction string, isTunnelSocket bool) {
	switch {
	case localPort == layer.TunnelPort:
		return directionInbound, true
	case remotePort == layer.TunnelPort:
		return directionOutbound, true
	}
	return "", false
}

func parseHexQueues(field string) (txQueue uint64, rxQueue uint64, err error) {
	tx, rx, found := strings.Cut(field, ":")
	if !found {
		return 0, 0, fmt.Errorf("queue field %q has no colon", field)
	}
	if txQueue, err = strconv.ParseUint(tx, 16, 64); err != nil {
		return 0, 0, fmt.Errorf("tx_queue %q: %w", tx, err)
	}
	if rxQueue, err = strconv.ParseUint(rx, 16, 64); err != nil {
		return 0, 0, fmt.Errorf("rx_queue %q: %w", rx, err)
	}
	return txQueue, rxQueue, nil
}

func parseHexSocketAddress(field string) (address string, port int, err error) {
	hexAddress, hexPort, found := strings.Cut(field, ":")
	if !found {
		return "", 0, fmt.Errorf("socket address %q has no colon", field)
	}
	parsedPort, err := strconv.ParseUint(hexPort, 16, 16)
	if err != nil {
		return "", 0, fmt.Errorf("port %q: %w", hexPort, err)
	}
	ip, err := parseKernelHexIP(hexAddress)
	if err != nil {
		return "", 0, err
	}
	return ip.String(), int(parsedPort), nil
}

func parseKernelHexIP(hexAddress string) (net.IP, error) {
	raw, err := hex.DecodeString(hexAddress)
	if err != nil {
		return nil, fmt.Errorf("address %q: %w", hexAddress, err)
	}
	switch len(hexAddress) {
	case ipv4HexLength:
		return net.IPv4(raw[3], raw[2], raw[1], raw[0]), nil
	case ipv6HexLength:
		return ipv6FromKernelWords(raw), nil
	}
	return nil, fmt.Errorf("address %q is neither ipv4 nor ipv6", hexAddress)
}

func ipv6FromKernelWords(raw []byte) net.IP {
	ip := make(net.IP, net.IPv6len)
	for word := 0; word < net.IPv6len; word += ipv6WordBytes {
		for offset := 0; offset < ipv6WordBytes; offset++ {
			ip[word+offset] = raw[word+ipv6WordBytes-1-offset]
		}
	}
	return ip
}
