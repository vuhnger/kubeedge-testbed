package registry

import (
	"context"
	"fmt"
	"github.com/google/go-containerregistry/pkg/name"
	"github.com/google/go-containerregistry/pkg/v1/remote"
	"strings"
)

const (
	Old      = "registry.cloud:5000/web:v1"
	Next     = "registry.cloud:5000/web:v2"
	Client   = "registry.cloud:5000/client:2"
	EdgeMesh = "registry.cloud:5000/edgemesh-agent"
)

type Image struct {
	Reference string
	Manifest  string
	Config    string
	Layer     string
	Bytes     int64
	Snapshot  string
}

func Pin(ctx context.Context, tag string) (string, error) {
	ref, err := name.NewTag(strings.Replace(tag, "registry.cloud:", "127.0.0.1:", 1), name.Insecure)
	if err != nil {
		return "", err
	}
	descriptor, err := remote.Head(ref, remote.WithContext(ctx))
	if err != nil {
		return "", err
	}
	return tag[:strings.LastIndex(tag, ":")] + "@" + descriptor.Digest.String(), nil
}

func Resolve(ctx context.Context, tag string) (Image, error) {
	ref, err := name.NewTag(strings.Replace(tag, "registry.cloud:", "127.0.0.1:", 1), name.Insecure)
	if err != nil {
		return Image{}, err
	}
	image, err := remote.Image(ref, remote.WithContext(ctx))
	if err != nil {
		return Image{}, err
	}
	digest, err := image.Digest()
	if err != nil {
		return Image{}, err
	}
	manifest, err := image.Manifest()
	if err != nil {
		return Image{}, err
	}
	config, err := image.ConfigFile()
	if err != nil {
		return Image{}, err
	}
	if len(manifest.Layers) != 1 || len(config.RootFS.DiffIDs) != 1 || config.Architecture != "amd64" || config.OS != "linux" {
		return Image{}, fmt.Errorf("%s: expected a single linux/amd64 layer", tag)
	}
	layer := manifest.Layers[0]
	return Image{Reference: tag[:strings.LastIndex(tag, ":")] + "@" + digest.String(), Manifest: digest.Hex, Config: manifest.Config.Digest.Hex, Layer: layer.Digest.Hex, Bytes: layer.Size, Snapshot: config.RootFS.DiffIDs[0].Hex}, nil
}
