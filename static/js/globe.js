/**
 * POD21 Provider Globe
 * Three.js based interactive globe showing 3D print providers worldwide
 */

class ProviderGlobe {
    constructor(containerId, options = {}) {
        this.container = document.getElementById(containerId);
        if (!this.container) {
            console.error('Globe container not found:', containerId);
            return;
        }

        // Configuration
        this.options = {
            autoRotate: true,
            autoRotateSpeed: 0.3,
            enableZoom: true,
            minDistance: 1.5,
            maxDistance: 4,
            initialDistance: 2.5,
            markerColor: 0xffffff,
            markerHoverColor: 0x22c55e,
            earthColor: 0x1a1a1a,
            atmosphereColor: 0x3a3a3a,
            ...options
        };

        this.markers = [];
        this.providers = [];
        this.selectedProvider = null;
        this.raycaster = new THREE.Raycaster();
        this.mouse = new THREE.Vector2();
        this.hoveredMarker = null;

        this.init();
        this.animate();
        this.loadProviders();
    }

    init() {
        // Scene
        this.scene = new THREE.Scene();
        this.scene.background = new THREE.Color(0x0a0a0a);

        // Camera
        const aspect = this.container.clientWidth / this.container.clientHeight;
        this.camera = new THREE.PerspectiveCamera(45, aspect, 0.1, 100);
        this.camera.position.z = this.options.initialDistance;

        // Renderer
        this.renderer = new THREE.WebGLRenderer({
            antialias: true,
            alpha: true
        });
        this.renderer.setSize(this.container.clientWidth, this.container.clientHeight);
        this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
        this.container.appendChild(this.renderer.domElement);

        // Controls
        this.controls = new THREE.OrbitControls(this.camera, this.renderer.domElement);
        this.controls.enableDamping = true;
        this.controls.dampingFactor = 0.05;
        this.controls.enablePan = false;
        this.controls.enableZoom = this.options.enableZoom;
        this.controls.minDistance = this.options.minDistance;
        this.controls.maxDistance = this.options.maxDistance;
        this.controls.autoRotate = this.options.autoRotate;
        this.controls.autoRotateSpeed = this.options.autoRotateSpeed;

        // Create Earth
        this.createEarth();
        this.createAtmosphere();
        this.createStars();

        // Lighting
        const ambientLight = new THREE.AmbientLight(0xffffff, 0.4);
        this.scene.add(ambientLight);

        const directionalLight = new THREE.DirectionalLight(0xffffff, 0.8);
        directionalLight.position.set(5, 3, 5);
        this.scene.add(directionalLight);

        // Event listeners
        window.addEventListener('resize', () => this.onWindowResize());
        this.renderer.domElement.addEventListener('mousemove', (e) => this.onMouseMove(e));
        this.renderer.domElement.addEventListener('click', (e) => this.onClick(e));

        // Touch support
        this.renderer.domElement.addEventListener('touchstart', (e) => this.onTouchStart(e));
    }

    createEarth() {
        const geometry = new THREE.SphereGeometry(1, 64, 64);

        // Create procedural earth texture (dark theme)
        const canvas = document.createElement('canvas');
        canvas.width = 2048;
        canvas.height = 1024;
        const ctx = canvas.getContext('2d');

        // Dark base
        ctx.fillStyle = '#1a1a1a';
        ctx.fillRect(0, 0, canvas.width, canvas.height);

        // Add subtle grid lines (longitude/latitude)
        ctx.strokeStyle = '#2a2a2a';
        ctx.lineWidth = 1;

        // Longitude lines
        for (let i = 0; i <= 24; i++) {
            ctx.beginPath();
            ctx.moveTo((canvas.width / 24) * i, 0);
            ctx.lineTo((canvas.width / 24) * i, canvas.height);
            ctx.stroke();
        }

        // Latitude lines
        for (let i = 0; i <= 12; i++) {
            ctx.beginPath();
            ctx.moveTo(0, (canvas.height / 12) * i);
            ctx.lineTo(canvas.width, (canvas.height / 12) * i);
            ctx.stroke();
        }

        const texture = new THREE.CanvasTexture(canvas);
        texture.wrapS = THREE.RepeatWrapping;
        texture.wrapT = THREE.ClampToEdgeWrapping;

        const material = new THREE.MeshPhongMaterial({
            map: texture,
            bumpScale: 0.02,
            specular: new THREE.Color(0x333333),
            shininess: 5
        });

        this.earth = new THREE.Mesh(geometry, material);
        this.scene.add(this.earth);

        // Add country outlines if GeoJSON is available
        this.loadCountryOutlines();
    }

    async loadCountryOutlines() {
        try {
            // Try to load world countries GeoJSON
            const response = await fetch('https://raw.githubusercontent.com/datasets/geo-countries/master/data/countries.geojson');
            if (!response.ok) return;

            const data = await response.json();
            this.drawCountryOutlines(data);
        } catch (e) {
            console.log('Country outlines not loaded');
        }
    }

    drawCountryOutlines(geojson) {
        const material = new THREE.LineBasicMaterial({
            color: 0x3a3a3a,
            transparent: true,
            opacity: 0.5
        });

        geojson.features.forEach(feature => {
            if (feature.geometry.type === 'Polygon') {
                this.drawPolygon(feature.geometry.coordinates[0], material);
            } else if (feature.geometry.type === 'MultiPolygon') {
                feature.geometry.coordinates.forEach(polygon => {
                    this.drawPolygon(polygon[0], material);
                });
            }
        });
    }

    drawPolygon(coordinates, material) {
        const points = [];
        coordinates.forEach(coord => {
            const pos = this.latLongToVector3(coord[1], coord[0], 1.001);
            points.push(pos);
        });

        const geometry = new THREE.BufferGeometry().setFromPoints(points);
        const line = new THREE.Line(geometry, material);
        this.earth.add(line);
    }

    createAtmosphere() {
        const geometry = new THREE.SphereGeometry(1.02, 64, 64);
        const material = new THREE.ShaderMaterial({
            vertexShader: `
                varying vec3 vNormal;
                void main() {
                    vNormal = normalize(normalMatrix * normal);
                    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
                }
            `,
            fragmentShader: `
                varying vec3 vNormal;
                void main() {
                    float intensity = pow(0.7 - dot(vNormal, vec3(0.0, 0.0, 1.0)), 2.0);
                    gl_FragColor = vec4(0.3, 0.3, 0.3, 1.0) * intensity;
                }
            `,
            blending: THREE.AdditiveBlending,
            side: THREE.BackSide,
            transparent: true
        });

        this.atmosphere = new THREE.Mesh(geometry, material);
        this.scene.add(this.atmosphere);
    }

    createStars() {
        const geometry = new THREE.BufferGeometry();
        const vertices = [];

        for (let i = 0; i < 2000; i++) {
            const x = (Math.random() - 0.5) * 100;
            const y = (Math.random() - 0.5) * 100;
            const z = (Math.random() - 0.5) * 100;

            // Only add stars that are far enough from center
            if (Math.sqrt(x*x + y*y + z*z) > 10) {
                vertices.push(x, y, z);
            }
        }

        geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));

        const material = new THREE.PointsMaterial({
            color: 0x444444,
            size: 0.05,
            sizeAttenuation: true
        });

        this.stars = new THREE.Points(geometry, material);
        this.scene.add(this.stars);
    }

    latLongToVector3(lat, lng, radius) {
        const phi = (90 - lat) * (Math.PI / 180);
        const theta = (lng + 180) * (Math.PI / 180);

        const x = -radius * Math.sin(phi) * Math.cos(theta);
        const y = radius * Math.cos(phi);
        const z = radius * Math.sin(phi) * Math.sin(theta);

        return new THREE.Vector3(x, y, z);
    }

    async loadProviders() {
        try {
            const response = await fetch('/api/provider/public');
            if (!response.ok) throw new Error('Failed to load providers');

            this.providers = await response.json();
            console.log('Loaded providers:', this.providers.length);
            this.providers.forEach(provider => this.addProviderMarker(provider));

            // If no providers, show demo markers
            if (this.providers.length === 0) {
                this.addDemoMarkers();
            }
        } catch (e) {
            console.error('Error loading providers:', e);
            // Add demo markers if API fails
            this.addDemoMarkers();
        }
    }

    addDemoMarkers() {
        // Demo data for testing
        const demoProviders = [
            { id: 1, name: 'Berlin 3D Print', latitude: 52.52, longitude: 13.405, city: 'Berlin', country: 'Germany' },
            { id: 2, name: 'NYC Makers', latitude: 40.7128, longitude: -74.006, city: 'New York', country: 'USA' },
            { id: 3, name: 'Tokyo Print Lab', latitude: 35.6762, longitude: 139.6503, city: 'Tokyo', country: 'Japan' },
            { id: 4, name: 'London Fab', latitude: 51.5074, longitude: -0.1278, city: 'London', country: 'UK' },
            { id: 5, name: 'Sydney 3D', latitude: -33.8688, longitude: 151.2093, city: 'Sydney', country: 'Australia' }
        ];

        demoProviders.forEach(provider => {
            this.providers.push(provider);
            this.addProviderMarker(provider);
        });
    }

    addProviderMarker(provider) {
        const pos = this.latLongToVector3(provider.latitude, provider.longitude, 1.02);

        // Create marker group
        const markerGroup = new THREE.Group();
        markerGroup.position.copy(pos);
        markerGroup.lookAt(0, 0, 0);
        markerGroup.rotateX(Math.PI / 2);

        // Marker point (glowing dot)
        const pointGeometry = new THREE.SphereGeometry(0.015, 16, 16);
        const pointMaterial = new THREE.MeshBasicMaterial({
            color: this.options.markerColor,
            transparent: true,
            opacity: 0.9
        });
        const point = new THREE.Mesh(pointGeometry, pointMaterial);
        markerGroup.add(point);

        // Pulse ring
        const ringGeometry = new THREE.RingGeometry(0.02, 0.025, 32);
        const ringMaterial = new THREE.MeshBasicMaterial({
            color: this.options.markerColor,
            transparent: true,
            opacity: 0.5,
            side: THREE.DoubleSide
        });
        const ring = new THREE.Mesh(ringGeometry, ringMaterial);
        markerGroup.add(ring);

        // Store provider data
        markerGroup.userData = provider;
        markerGroup.userData.point = point;
        markerGroup.userData.ring = ring;
        markerGroup.userData.originalScale = 1;

        this.markers.push(markerGroup);
        this.scene.add(markerGroup);

        // Animate ring
        this.animateMarkerRing(ring);
    }

    animateMarkerRing(ring) {
        const animate = () => {
            if (!ring.parent) return;

            ring.scale.x += 0.01;
            ring.scale.y += 0.01;
            ring.material.opacity -= 0.005;

            if (ring.material.opacity <= 0) {
                ring.scale.set(1, 1, 1);
                ring.material.opacity = 0.5;
            }

            requestAnimationFrame(animate);
        };
        animate();
    }

    onMouseMove(event) {
        const rect = this.renderer.domElement.getBoundingClientRect();
        this.mouse.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        this.mouse.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;

        this.checkHover();
    }

    onTouchStart(event) {
        if (event.touches.length === 1) {
            const rect = this.renderer.domElement.getBoundingClientRect();
            this.mouse.x = ((event.touches[0].clientX - rect.left) / rect.width) * 2 - 1;
            this.mouse.y = -((event.touches[0].clientY - rect.top) / rect.height) * 2 + 1;
        }
    }

    checkHover() {
        this.raycaster.setFromCamera(this.mouse, this.camera);

        // Get all marker points for intersection
        const markerPoints = this.markers.map(m => m.userData.point);
        const intersects = this.raycaster.intersectObjects(markerPoints);

        // Reset previous hover
        if (this.hoveredMarker) {
            this.hoveredMarker.userData.point.material.color.setHex(this.options.markerColor);
            this.hoveredMarker.scale.set(1, 1, 1);
            this.renderer.domElement.style.cursor = 'default';
        }

        if (intersects.length > 0) {
            const marker = intersects[0].object.parent;
            marker.userData.point.material.color.setHex(this.options.markerHoverColor);
            marker.scale.set(1.5, 1.5, 1.5);
            this.hoveredMarker = marker;
            this.renderer.domElement.style.cursor = 'pointer';
        } else {
            this.hoveredMarker = null;
        }
    }

    onClick(event) {
        if (this.hoveredMarker) {
            this.selectProvider(this.hoveredMarker.userData);
        }
    }

    selectProvider(provider) {
        this.selectedProvider = provider;

        // Focus camera on provider
        this.focusOnProvider(provider);

        // Dispatch custom event
        const event = new CustomEvent('providerSelected', {
            detail: provider
        });
        window.dispatchEvent(event);

        // Show popup
        this.showProviderPopup(provider);
    }

    focusOnProvider(provider) {
        const targetPos = this.latLongToVector3(provider.latitude, provider.longitude, 2.5);

        // Animate camera
        const startPos = this.camera.position.clone();
        const startTime = Date.now();
        const duration = 1000;

        const animateCamera = () => {
            const elapsed = Date.now() - startTime;
            const progress = Math.min(elapsed / duration, 1);
            const eased = 1 - Math.pow(1 - progress, 3); // Ease out cubic

            this.camera.position.lerpVectors(startPos, targetPos, eased);
            this.camera.lookAt(0, 0, 0);

            if (progress < 1) {
                requestAnimationFrame(animateCamera);
            }
        };

        // Stop auto rotation when focusing
        this.controls.autoRotate = false;
        animateCamera();
    }

    showProviderPopup(provider) {
        // Remove existing popup
        const existingPopup = document.getElementById('provider-popup');
        if (existingPopup) existingPopup.remove();

        // Create popup
        const popup = document.createElement('div');
        popup.id = 'provider-popup';
        popup.className = 'provider-popup';
        popup.innerHTML = `
            <button class="popup-close" onclick="this.parentElement.remove()">&times;</button>
            ${provider.logo_url ? `<img src="${provider.logo_url}" class="provider-logo" alt="${provider.name}">` : ''}
            <h3>${provider.name}</h3>
            ${provider.bio ? `<p class="provider-bio">${provider.bio}</p>` : ''}
            <div class="provider-location">
                <span class="location-icon">&#128205;</span>
                ${provider.city || ''}${provider.city && provider.country ? ', ' : ''}${provider.country || ''}
            </div>
            ${provider.lightning_address ? `
            <div class="provider-lightning">
                <span class="lightning-icon">&#9889;</span>
                ${provider.lightning_address}
            </div>
            ` : ''}
            <div class="provider-stats">
                ${provider.rating ? `<span class="stat">&#9733; ${provider.rating.toFixed(1)}</span>` : ''}
                ${provider.total_orders ? `<span class="stat">${provider.total_orders} orders</span>` : ''}
            </div>
            <a href="/provider/${provider.id}" class="btn btn-primary popup-btn">View Profile</a>
            <button onclick="globe.selectForOrder(${provider.id})" class="btn btn-secondary popup-btn">Select Provider</button>
        `;

        document.body.appendChild(popup);

        // Position popup
        setTimeout(() => popup.classList.add('visible'), 10);
    }

    selectForOrder(providerId) {
        // Store selected provider for order
        sessionStorage.setItem('selectedProviderId', providerId);
        window.location.href = '/?provider=' + providerId;
    }

    onWindowResize() {
        const width = this.container.clientWidth;
        const height = this.container.clientHeight;

        this.camera.aspect = width / height;
        this.camera.updateProjectionMatrix();
        this.renderer.setSize(width, height);
    }

    animate() {
        requestAnimationFrame(() => this.animate());

        this.controls.update();

        // Slowly rotate stars
        if (this.stars) {
            this.stars.rotation.y += 0.0001;
        }

        this.renderer.render(this.scene, this.camera);
    }

    // Public methods
    setAutoRotate(enabled) {
        this.controls.autoRotate = enabled;
    }

    resetView() {
        this.controls.autoRotate = this.options.autoRotate;
        this.camera.position.set(0, 0, this.options.initialDistance);
        this.camera.lookAt(0, 0, 0);

        // Close popup
        const popup = document.getElementById('provider-popup');
        if (popup) popup.remove();
    }

    filterProviders(filter) {
        // Filter markers based on criteria
        this.markers.forEach(marker => {
            const provider = marker.userData;
            let visible = true;

            if (filter.country && provider.country !== filter.country) {
                visible = false;
            }
            if (filter.material && provider.materials && !provider.materials.includes(filter.material)) {
                visible = false;
            }

            marker.visible = visible;
        });
    }

    highlightNearestProvider(lat, lng) {
        let nearest = null;
        let minDist = Infinity;

        this.providers.forEach(provider => {
            const dist = this.haversineDistance(lat, lng, provider.latitude, provider.longitude);
            if (dist < minDist) {
                minDist = dist;
                nearest = provider;
            }
        });

        if (nearest) {
            this.selectProvider(nearest);
        }
    }

    haversineDistance(lat1, lon1, lat2, lon2) {
        const R = 6371; // Earth's radius in km
        const dLat = (lat2 - lat1) * Math.PI / 180;
        const dLon = (lon2 - lon1) * Math.PI / 180;
        const a =
            Math.sin(dLat/2) * Math.sin(dLat/2) +
            Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
            Math.sin(dLon/2) * Math.sin(dLon/2);
        const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1-a));
        return R * c;
    }
}

// Initialize globe when DOM is ready
let globe;
document.addEventListener('DOMContentLoaded', () => {
    const container = document.getElementById('globe-container');
    if (container) {
        globe = new ProviderGlobe('globe-container');
    }
});
